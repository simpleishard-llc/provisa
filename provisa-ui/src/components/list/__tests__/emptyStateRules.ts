// Copyright (c) 2026 Kenneth Stott
// Canary: 56d39dd7-22b1-481a-bf01-d027402ff958
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 16, read from a component's source: an empty list or panel is drawn only by
// `EmptyState`. A `ListEmpty`'s children and a `SortGroupTable`'s `empty` are `EmptyState`s (a
// condition may choose between them), and an i18n key `*.empty` or `*.noMatch` is said only inside
// an `EmptyState`.

/**
 * Keys named `*.empty` that are not an empty list or panel, and why: nothing is there to do.
 */
const NOT_AN_EMPTY_STATE: Readonly<Record<string, string>> = {
  "detailFields.empty": "an unset field's value, drawn as a dash beside its label",
};

export type EmptyStateRule = "list-empty-text" | "sort-group-empty-text" | "empty-key-outside";

export interface EmptyStateViolation {
  rule: EmptyStateRule;
  /** 1-based line of the offending element or key. */
  line: number;
}

/** The index just past the `}` closing the `{` at `open`, skipping strings and template text. */
export function closeBrace(src: string, open: number): number {
  let depth = 0;
  for (let i = open; i < src.length; i++) {
    const c = src[i];
    if (c === '"' || c === "'" || c === "`") {
      const q = c;
      for (i++; i < src.length && src[i] !== q; i++) if (src[i] === "\\") i++;
    } else if (c === "{") depth++;
    else if (c === "}" && --depth === 0) return i + 1;
  }
  return src.length;
}

/** The index just past the `>` ending the opening tag that starts at `start`; `selfClosing` if `/>`. */
export function openingTagEnd(src: string, start: number): { end: number; selfClosing: boolean } {
  for (let i = start + 1; i < src.length; i++) {
    const c = src[i];
    if (c === "{") i = closeBrace(src, i) - 1;
    else if (c === '"' || c === "'") {
      const q = c;
      for (i++; i < src.length && src[i] !== q; i++);
    } else if (c === ">") return { end: i + 1, selfClosing: src[i - 1] === "/" };
  }
  return { end: src.length, selfClosing: true };
}

/** The [start, end) spans of every `<Name …>` element, its children included. */
export function elementSpans(src: string, name: string): [number, number][] {
  const spans: [number, number][] = [];
  const open = new RegExp(`<${name.replace(".", "\\.")}\\b`, "g");
  for (let m = open.exec(src); m !== null; m = open.exec(src)) {
    const { end, selfClosing } = openingTagEnd(src, m.index);
    if (selfClosing) {
      spans.push([m.index, end]);
      continue;
    }
    const close = src.indexOf(`</${name}>`, end);
    spans.push([m.index, close < 0 ? src.length : close + name.length + 3]);
  }
  return spans;
}

export const lineOf = (src: string, index: number) => src.slice(0, index).split("\n").length;

/**
 * Whether `expr` (JSX children or a prop's expression) says anything but `EmptyState`s: text,
 * another element, a translated string, or a string literal chosen by a condition.
 */
function saysOtherThanEmptyState(expr: string): boolean {
  let rest = expr;
  for (const [s, e] of elementSpans(expr, "EmptyState").reverse()) {
    rest = rest.slice(0, s) + rest.slice(e);
  }
  rest = rest.replace(/\{\/\*[\s\S]*?\*\/\}/g, "").replace(/\/\*[\s\S]*?\*\//g, "");
  if (/<[A-Za-z]/.test(rest)) return true;
  if (/\bt\(/.test(rest)) return true;
  if (/[?:]\s*["'`]/.test(rest)) return true;
  if (/^\s*["'`]/.test(rest)) return true;
  // JSX text outside any expression.
  let depth = 0;
  for (const c of rest) {
    if (c === "{") depth++;
    else if (c === "}") depth--;
    else if (depth === 0 && /\S/.test(c)) return true;
  }
  return false;
}

export function checkEmptyStateRules(source: string): EmptyStateViolation[] {
  const out: EmptyStateViolation[] = [];

  for (const [start, end] of elementSpans(source, "ListEmpty")) {
    const { end: tagEnd, selfClosing } = openingTagEnd(source, start);
    if (selfClosing) {
      out.push({ rule: "list-empty-text", line: lineOf(source, start) });
      continue;
    }
    const children = source.slice(tagEnd, end - "</ListEmpty>".length);
    if (saysOtherThanEmptyState(children)) {
      out.push({ rule: "list-empty-text", line: lineOf(source, start) });
    }
  }

  for (const [start] of elementSpans(source, "SortGroupTable")) {
    const { end: tagEnd } = openingTagEnd(source, start);
    const tag = source.slice(start, tagEnd);
    const prop = /\bempty=/.exec(tag);
    if (prop === null) continue;
    const at = prop.index + prop[0].length;
    const value =
      tag[at] === "{" ? tag.slice(at + 1, closeBrace(tag, at) - 1) : tag.slice(at).split(/\s/)[0];
    if (tag[at] !== "{" || saysOtherThanEmptyState(value)) {
      out.push({ rule: "sort-group-empty-text", line: lineOf(source, start + prop.index) });
    }
  }

  // A picker's option list that matches nothing (`Combobox.Empty`) is part of the field typed in,
  // not a list or panel of the screen: its next step is to type something else.
  const inside = [...elementSpans(source, "EmptyState"), ...elementSpans(source, "Combobox.Empty")];
  const key = /\bt\(\s*["'`]([\w.-]+\.(?:empty|noMatch))["'`]/g;
  for (let m = key.exec(source); m !== null; m = key.exec(source)) {
    const at = m.index;
    if (m[1] in NOT_AN_EMPTY_STATE) continue;
    if (!inside.some(([s, e]) => at > s && at < e)) {
      out.push({ rule: "empty-key-outside", line: lineOf(source, at) });
    }
  }
  return out;
}
