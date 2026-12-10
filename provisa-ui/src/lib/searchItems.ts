// Copyright (c) 2026 Kenneth Stott
// Canary: 3bae7aa9-d0f4-4f95-8a70-5cafcfe335d4
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2143 (PAGE SEARCH USES THE WEB-SEARCH SYNTAX): every page search reads what people type into
// a web search, as the term list (the server's search_items, glossary.py) and the Ontology View's
// graph also read it. Items separated by spaces are all required; the word or between two items
// means either, and binds tighter than a space; an item with a leading - must not be found; a
// phrase in double quotes is one item, spaces and all. A - counts only at the start of an item; a
// quoted or, or a quoted text beginning with -, is searched as text. A leading, trailing or doubled
// or, a lone -, and stray quote marks are dropped. (Amended 2026-12-10, PARENTHESES GROUP ITEMS:)
// parentheses group items, read by the same rules inside, and a group stands where an item does:
// (shelter breed pets) or vet. Groups nest; a - before a group excludes the whole group; a
// parenthesis inside quotes is text; an unmatched parenthesis is dropped. The cases both sides
// answer alike are in tests/fixtures/page_search_cases.json.

/** One item of a search: its text, lower-cased, and whether it must not be found. */
export interface SearchItem {
  text: string;
  excluded: boolean;
}

/** A parenthesised group of a search: the search inside it, and whether it must not hold. */
export interface SearchGroup {
  groups: SearchGroups;
  excluded: boolean;
}

/** What stands in a search where an item may: an item or a parenthesised group. */
export type SearchTerm = SearchItem | SearchGroup;

/** A search as it is read: every group must hold, and a group holds when any of its terms does
 * (the terms joined by or). No groups is no search. */
export type SearchGroups = SearchTerm[][];

const TOKEN = /(-?)"([^"]*)"|(-?)(\()|(\))|([^\s()]+)/g;

type Token = SearchItem | "or" | "(" | "-(" | ")";

/** The search's tokens, an unmatched parenthesis dropped. */
function tokens(q: string): Token[] {
  const out: Token[] = [];
  const open: number[] = [];
  const matched = new Set<number>();
  for (const m of q.matchAll(TOKEN)) {
    if (m[4] !== undefined) {
      open.push(out.length);
      out.push(m[3] === "-" ? "-(" : "(");
      continue;
    }
    if (m[5] !== undefined) {
      const at = open.pop();
      if (at === undefined) continue;
      matched.add(at).add(out.length);
      out.push(")");
      continue;
    }
    let text: string;
    let excluded: boolean;
    if (m[6] === undefined) {
      text = m[2];
      excluded = m[1] === "-";
    } else {
      const word = m[6].replaceAll('"', "");
      if (word.toLowerCase() === "or") {
        out.push("or");
        continue;
      }
      excluded = word.startsWith("-");
      text = excluded ? word.slice(1) : word;
    }
    text = text.trim().toLowerCase();
    if (text) out.push({ text, excluded });
  }
  return out.filter((t, i) => typeof t === "object" || t === "or" || matched.has(i));
}

export function searchItems(q: string): SearchGroups {
  const toks = tokens(q);
  let at = 0;
  const level = (): SearchGroups => {
    const groups: SearchGroups = [];
    let either = false;
    while (at < toks.length) {
      const t = toks[at++];
      if (t === ")") break;
      if (t === "or") {
        either = groups.length > 0;
        continue;
      }
      let term: SearchTerm;
      if (t === "(" || t === "-(") {
        const inner = level();
        if (inner.length === 0) continue;
        term = { groups: inner, excluded: t === "-(" };
      } else term = t;
      if (either) groups[groups.length - 1].push(term);
      else groups.push([term]);
      either = false;
    }
    return groups;
  };
  return level();
}

/** Whether ``texts`` hold the search ``groups`` (case-insensitive): an item is found when it is in
 * any of the texts. */
export function matchesSearch(texts: (string | null | undefined)[], groups: SearchGroups): boolean {
  const hay = texts.filter((t): t is string => !!t).map((t) => t.toLowerCase());
  const holds = (gs: SearchGroups): boolean => gs.every((g) => g.some(found));
  const found = (t: SearchTerm): boolean =>
    ("text" in t ? hay.some((h) => h.includes(t.text)) : holds(t.groups)) !== t.excluded;
  return holds(groups);
}

/** A page's search over a row's ``texts``: an empty search keeps every row. The one rule every
 * page-level search bar follows (FilterInput's pages, the glossary's list and graph). */
export function matchesQuery(texts: (string | null | undefined)[], query: string): boolean {
  return matchesSearch(texts, searchItems(query));
}
