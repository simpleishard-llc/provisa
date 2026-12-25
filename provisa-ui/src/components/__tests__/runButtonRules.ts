// Copyright (c) 2026 Kenneth Stott
// Canary: 5b0d3c1e-7a94-4c55-9f27-1f6f0f0f6c2a
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// What the run-button guard reads out of one component file (runButtonGuard.test.ts): every button
// whose English name begins with Run, Send or Execute, which draws the Play icon, or which the app's
// Run shortcut presses, and that says nothing of whether pressing it changes something.

import ts from "typescript";

export interface UnmarkedRun {
  line: number;
  name: string;
}

/** Elements a press acts on. */
const PRESSED = /(^button|Button|ActionIcon|Menu\.Item)$/;

/** Buttons that take the mark as a prop of their own: they draw only the props they name, so the
 * attribute written on one never reaches the page. */
const OWN_PROP: Readonly<Record<string, string>> = { HoverBarButton: "changes" };
const MARK = "data-changes";

/** A name may start with a symbol ("▶ Run"). */
const RUNS = /^[^\p{L}]*(re-?)?(run|send|execute)\b/iu;

const opening = (n: ts.Node): ts.JsxOpeningLikeElement | null =>
  ts.isJsxElement(n) ? n.openingElement : ts.isJsxSelfClosingElement(n) ? n : null;

/** The English texts in `root`, but for those of a button inside it: each catalogue key's, each text's. */
function englishIn(root: ts.Node, english: (key: string) => string | undefined): string[] {
  const out: string[] = [];
  const visit = (n: ts.Node): void => {
    const open = opening(n);
    if (open && PRESSED.test(open.tagName.getText())) return;
    if (ts.isJsxText(n)) out.push(n.text.trim());
    if (ts.isStringLiteral(n)) {
      // A catalogue key, whatever the translator is called here; else the text itself.
      const text = english(n.text) ?? (n.parent === root ? n.text : undefined);
      if (text !== undefined) out.push(text);
    }
    ts.forEachChild(n, visit);
  };
  ts.forEachChild(root, visit);
  return out;
}

/** Whether `button` draws the Play icon, in an attribute or as its content: "Sample >" is a Run. */
function drawsPlay(button: ts.Node): boolean {
  let found = false;
  const visit = (n: ts.Node): void => {
    const tag = opening(n)?.tagName.getText();
    if (tag === "Play") found = true;
    if (found || (tag !== undefined && PRESSED.test(tag))) return;
    ts.forEachChild(n, visit);
  };
  const open = opening(button)!;
  ts.forEachChild(open, visit);
  if (ts.isJsxElement(button)) button.children.forEach(visit);
  return found;
}

export function unmarkedRuns(
  file: string,
  source: string,
  english: (key: string) => string | undefined,
): UnmarkedRun[] {
  const sf = ts.createSourceFile(file, source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const out: UnmarkedRun[] = [];
  const visit = (n: ts.Node): void => {
    const open = opening(n);
    const tag = open?.tagName.getText() ?? "";
    if (open && PRESSED.test(tag)) {
      const attrs = open.attributes.properties.filter(ts.isJsxAttribute);
      const named = attrs.filter((a) => /^(label|aria-label|children)$/.test(a.name.getText()));
      const names = [
        ...named.flatMap((a) => englishIn(a, english)),
        ...(ts.isJsxElement(n) ? n.children : []).flatMap((c) =>
          ts.isJsxText(c)
            ? [c.text.trim()]
            : opening(c) && PRESSED.test(opening(c)!.tagName.getText())
              ? []
              : englishIn(c, english),
        ),
      ];
      const shortcut = attrs.some(
        (a) =>
          a.name.getText() === "shortcut" &&
          a.initializer !== undefined &&
          ts.isStringLiteral(a.initializer) &&
          a.initializer.text === "run",
      );
      const name =
        names.find((text) => RUNS.test(text)) ??
        (shortcut ? "the Run shortcut" : drawsPlay(n) ? "the Play icon" : undefined);
      const mark = OWN_PROP[tag] ?? MARK;
      if (name !== undefined && !attrs.some((a) => a.name.getText() === mark)) {
        const line = sf.getLineAndCharacterOfPosition(n.getStart()).line + 1;
        out.push({ line, name });
      }
    }
    ts.forEachChild(n, visit);
  };
  visit(sf);
  return out;
}
