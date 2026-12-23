// Copyright (c) 2026 Kenneth Stott
// Canary: 41ba39d6-ca7e-4e40-8c84-5b659677764c
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2376 (amended 2026-12-23): the objects a query names and the domains each is of, against the
// navbar's domain selection. One resolver per language gives the names; what is done with those
// outside the selection is the same on every Explore page.

import { domainToSqlName } from "../../naming";

/** One object a query names: its text where the query writes it, and the domains it is of. Several
 * where the name is one object's of several (a metric, a glossary term) or a bare name more than
 * one domain has: it is outside the selection only when none of them is selected. */
export interface NamedObject {
  text: string;
  from: number;
  to: number;
  domains: readonly string[];
}

/** The navbar's selection, as DomainFilterContext holds it. */
export interface DomainSelection {
  /** The domains the acting roles read. */
  domains: readonly string[];
  checkedDomains: ReadonlySet<string>;
  domainsEnabled: boolean;
}

/** Whether the selection leaves any of the role's domains out. None checked narrows nothing. */
export function selectionNarrows(s: DomainSelection): boolean {
  return (
    s.domainsEnabled && s.checkedDomains.size > 0 && s.domains.some((d) => !s.checkedDomains.has(d))
  );
}

/** Those of ``names`` the selection leaves out, each with its domains the role reads. A name of no
 * domain, or of domains the role may not read, is not one of them. */
export function outsideSelection(
  names: readonly NamedObject[],
  selection: DomainSelection,
): NamedObject[] {
  if (!selectionNarrows(selection)) return [];
  return names.flatMap((n) => {
    if (n.domains.some((d) => selection.checkedDomains.has(d))) return [];
    const readable = n.domains.filter((d) => selection.domains.includes(d));
    return readable.length > 0 ? [{ ...n, domains: readable }] : [];
  });
}

/** Each domain of ``names``, once, with the texts it is named by, in the query's order. */
export function namesByDomain(names: readonly NamedObject[]): Map<string, string[]> {
  const held = new Map<string, string[]>();
  for (const n of names)
    for (const d of n.domains) {
      const texts = held.get(d) ?? [];
      if (!texts.includes(n.text)) texts.push(n.text);
      held.set(d, texts);
    }
  return held;
}

/** The domain a request's path names, by its id or its SQL name, as a name; none for no domain. */
export function domainInPath(said: string, domains: readonly string[]): NamedObject[] {
  const domain = domains.find((d) => d === said || domainToSqlName(d) === said);
  return domain === undefined ? [] : [{ text: said, from: 0, to: 0, domains: [domain] }];
}

/** ``text`` with each match of ``skipped`` blanked, its length and lines kept, so what is found in
 * the rest stands where the query has it. */
export function blanked(text: string, skipped: RegExp): string {
  return text.replace(skipped, (m) => m.replace(/[^\n]/g, " "));
}
