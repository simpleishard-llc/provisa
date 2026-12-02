// Copyright (c) 2026 Kenneth Stott
// Canary: 86e72a1f-03dd-4ba8-9f2f-fe62ce15723b
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import type { SourceReach } from "../../api/admin";
import { BRAND_CARRIER, SOURCE_TYPES, TYPE_ALIAS } from "./constants";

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

export type ReachTag = "live" | "liveDev" | "liveDevIdentity" | "replica" | "unreachable";
export interface ReachInfo {
  tag: ReachTag;
  /** LIVE (attach), LIVE IN DEV MODE (a code type whose built sources land) and REPLICA (landed)
   *  are selectable on the current engine; unreachable is not. */
  selectable: boolean;
  /** Engine labels that read this type LIVE — the hint for a type unreachable on the current engine. */
  liveEngines: string[];
}

// Classify a source type against the CURRENTLY-configured engine, so the dropdown can annotate and
// gate it — LIVE (engine attaches it in place), LIVE IN DEV MODE (a code type whose dev-mode
// sources the engine attaches through their sidecar while its built sources land, REQ-2267),
// REPLICA (Provisa lands a refreshed copy the engine reads), or unreachable here but LIVE on another
// engine (REQ-947). Educates on the engine choice.
export function reachInfoFor(uiValue: string, reach: SourceReach | null): ReachInfo {
  if (!reach) return { tag: "live", selectable: true, liveEngines: [] };
  const t = backendType(uiValue);
  // kaggle (REQ-1780) is a client-side staging/download step, not a federated source type — it
  // has no connector and never appears in any engine's live/reachable_source_types, so this
  // engine-reach classification (REQ-947) always marked it unreachable and disabled the dropdown
  // option outright, on every engine including DuckDB (confirmed live). It creates ordinary
  // csv/parquet Sources once staged, which get their own correct reach classification then.
  if (t === "kaggle") return { tag: "live", selectable: true, liveEngines: [] };
  const current = reach.engines.find((e) => e.key === reach.engine);
  const liveEngines = reach.engines
    .filter((e) => (e.live_source_types ?? []).includes(t))
    .map((e) => e.label);
  if (current) {
    if ((current.live_source_types ?? []).includes(t))
      return { tag: "live", selectable: true, liveEngines };
    if ((current.dev_live_source_types ?? []).includes(t)) {
      // A built source is refused by name until the engine's server shares the identity directory.
      if ((current.identity_gated_source_types ?? []).includes(t))
        return { tag: "liveDevIdentity", selectable: true, liveEngines };
      return { tag: "liveDev", selectable: true, liveEngines };
    }
    if ((current.reachable_source_types ?? []).includes(t))
      return { tag: "replica", selectable: true, liveEngines };
  }
  return { tag: "unreachable", selectable: false, liveEngines };
}

export function reachSuffix(info: ReachInfo): string {
  if (info.tag === "live") return " · LIVE";
  if (info.tag === "liveDev" || info.tag === "liveDevIdentity") return " · LIVE in dev mode";
  if (info.tag === "replica") return " · REPLICA";
  return info.liveEngines.length ? ` · LIVE w/ ${info.liveEngines.join(", ")}` : " · unreachable";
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
