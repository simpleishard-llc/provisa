// Copyright (c) 2026 Kenneth Stott
// Canary: 4a7c2e81-9b35-4f0d-8e16-3c5b7a9d2e60
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 14: what the command palette jumps to. Its pages are the navigation's (NAV_GROUPS
// and the bar's own links), gated as the navigation gates them, so the palette offers no page the
// person may not open. Its objects are the server's name search, each linked to its panel only
// where the person may open the page it is on.

import type { NamedKind, NamedObject } from "../../api/names";
import { entityLink, pageLink, type EntityKind } from "../../lib/entityHref";
import { meetsRequirement } from "../../lib/capabilities";
import { detailHref } from "../list/useDetailParam";
import {
  NAV_BAR,
  NAV_GROUPS,
  type DropdownItem,
  type NavBarLink,
  type NavBarPage,
} from "../navGroups";

export interface PalettePage {
  to: string;
  labelKey: string;
  /** The i18n key of the section the page is in; none for a page of its own in the bar. */
  sectionKey: string | null;
  icon: DropdownItem["icon"] | null;
}

/** A page of the palette with what gates it: a section's entry, or a link of the bar. */
type GatedPage = PalettePage & { gate: { item: DropdownItem } | { link: NavBarLink | NavBarPage } };

/** Every page the navigation can lead to: each section's pages, then the bar's own links. */
export function allPalettePages(): GatedPage[] {
  const pages: GatedPage[] = [];
  for (const group of NAV_GROUPS) {
    for (const item of group.items) {
      if (item.comingSoon) continue;
      pages.push({
        to: item.to,
        labelKey: item.labelKey,
        sectionKey: group.labelKey,
        icon: item.icon,
        gate: { item },
      });
    }
  }
  for (const entry of NAV_BAR) {
    if (entry.kind !== "link") continue;
    for (const page of [entry, ...(entry.pages ?? [])]) {
      pages.push({
        to: page.to,
        labelKey: page.labelKey,
        sectionKey: page === entry ? null : entry.labelKey,
        icon: null,
        gate: { link: page },
      });
    }
  }
  return pages;
}

/** The pages `capabilities` open on this deployment: `billing` says it is hosted (REQ-1469,
 * REQ-1512), `regionsDeclared` that the platform declares regions (REQ-1922). */
export function palettePages(
  capabilities: readonly string[],
  billing: boolean,
  regionsDeclared: boolean,
): PalettePage[] {
  const caps = [...capabilities];
  return allPalettePages()
    .filter(({ gate }) => {
      if ("link" in gate) return meetsRequirement(caps, gate.link);
      const { item } = gate;
      return (
        meetsRequirement(caps, item) &&
        !(item.commercial && !billing) &&
        !(item.installedOnly && billing) &&
        !(item.regionsOnly && !regionsDeclared)
      );
    })
    .map(({ to, labelKey, sectionKey, icon }) => ({ to, labelKey, sectionKey, icon }));
}

/** The kinds the name search names that are an EntityKind of their own. */
const ENTITY_KIND: Record<Exclude<NamedKind, "view">, EntityKind> = {
  source: "source",
  table: "table",
  term: "term",
  metric: "metric",
  product: "product",
  document: "document",
  role: "role",
  tag: "tag",
};

/** The link to `named`'s panel when `capabilities` open the page it is on, else `undefined`: the
 * palette then leaves it out. */
export function objectLink(
  capabilities: readonly string[],
  named: NamedObject,
): string | undefined {
  const caps = [...capabilities];
  if (named.kind === "view") return pageLink(caps, detailHref("views", named.id));
  return entityLink(caps, ENTITY_KIND[named.kind], named.id);
}

const SEPARATORS = /[\s_.-]+/g;

/** `text` as names are compared: case, spaces, underscores, dots and hyphens ignored, as the
 * server's name search compares them. */
export function folded(text: string): string {
  return text.toLowerCase().replace(SEPARATORS, " ").trim();
}

/** Whether `name` holds `query`, compared as the server's name search compares names. */
export function holds(name: string, query: string): boolean {
  return folded(name).includes(folded(query));
}
