// Copyright (c) 2026 Kenneth Stott
// Canary: 12f04357-0f92-4b24-a274-665409dad595
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 13: what the status badge guard reads in a TSX source. A raw Mantine <Badge> whose
// element (its props and its children) reads a status or a state is a status drawn around the one
// StatusBadge; a file that declares a component named StatusBadge is a second status badge.

/** The end of the opening tag that starts at ``start`` (the index of its "<"), past its ">". A
 * comment between its props is passed over: an apostrophe there opens no string. */
function openingTagEnd(source: string, start: number): number {
  let depth = 0;
  let quote: string | null = null;
  for (let i = start + 1; i < source.length; i++) {
    const c = source[i];
    if (quote) {
      if (c === "\\") i++;
      else if (c === quote) quote = null;
      continue;
    }
    if (c === "/" && (source[i + 1] === "/" || source[i + 1] === "*")) {
      const [closer, past] = source[i + 1] === "/" ? ["\n", 0] : ["*/", 1];
      const close = source.indexOf(closer, i + 2);
      if (close < 0) return source.length;
      i = close + past;
      continue;
    }
    if (c === '"' || c === "'" || c === "`") quote = c;
    else if (c === "{") depth++;
    else if (c === "}") depth--;
    else if (c === ">" && depth === 0) return i + 1;
  }
  return source.length;
}

/** Each raw <Badge> element's source: its opening tag, and its children up to </Badge>. */
export function badgeElements(source: string): string[] {
  const out: string[] = [];
  const open = /<Badge(?![\w.])/g;
  for (let m = open.exec(source); m; m = open.exec(source)) {
    const tagEnd = openingTagEnd(source, m.index);
    if (source.slice(tagEnd - 2, tagEnd) === "/>") {
      out.push(source.slice(m.index, tagEnd));
      continue;
    }
    const close = source.indexOf("</Badge>", tagEnd);
    const end = close < 0 ? source.length : close + "</Badge>".length;
    out.push(source.slice(m.index, end));
    open.lastIndex = end;
  }
  return out;
}

/** A word that marks a badge as a status: status or state (not "statement"), or a lifecycle
 * status a badge names on its own. */
const STATUS_WORD =
  /[sS]tatus|STATUS|[sS]tate(?![a-z])|STATE(?![A-Z])|[wW]ithdrawn|[dD]eprecated|[rR]etired/;

/** The raw badges in a source that draw a status. */
export function rawStatusBadges(source: string): string[] {
  return badgeElements(source).filter((el) => STATUS_WORD.test(el));
}

/** Whether a source declares its own component named StatusBadge. */
export function declaresStatusBadge(source: string): boolean {
  return /(?:function|const|class)\s+StatusBadge\b/.test(source);
}
