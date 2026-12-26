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
// Run shortcut presses, and every button whose press sends a change, that says nothing of whether
// pressing it changes something.

import { dirname, resolve } from "node:path";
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

/** Buttons that carry the mark themselves, whatever they are given. */
const MARKS_ITSELF = new Set(["DestructiveConfirmButton", "StopButton"]);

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

// -- every button that sends a change (REQ-2471 review 2, R1) -----------------------------------

/** The methods of a request that changes something. */
const CHANGING = /^(PUT|POST|PATCH|DELETE)$/;

/** Each top-level function or arrow constant `sf` declares, by its name, with its body. */
function declared(sf: ts.SourceFile): Map<string, ts.Node> {
  const out = new Map<string, ts.Node>();
  sf.forEachChild((n) => {
    if (ts.isFunctionDeclaration(n) && n.name) out.set(n.name.text, n);
    if (ts.isVariableStatement(n))
      for (const d of n.declarationList.declarations)
        if (ts.isIdentifier(d.name) && d.initializer) out.set(d.name.text, d.initializer);
  });
  return out;
}

/** Whether `node` holds a name of `names`, or a string naming a changing method. */
function reaches(node: ts.Node, names: Set<string>, methods: boolean): boolean {
  let found = false;
  const visit = (n: ts.Node): void => {
    if (found) return;
    if (ts.isIdentifier(n) && names.has(n.text)) found = true;
    else if (methods && ts.isStringLiteralLike(n) && CHANGING.test(n.text)) found = true;
    else ts.forEachChild(n, visit);
  };
  visit(node);
  return found;
}

/** The names imported into `sf` from the modules of `changing`, each as it is named here, of the
 * functions those modules export that send a change. */
function importedChanges(
  sf: ts.SourceFile,
  file: string,
  changing: ReadonlyMap<string, Set<string>>,
): Set<string> {
  const out = new Set<string>();
  sf.forEachChild((n) => {
    if (!ts.isImportDeclaration(n) || !ts.isStringLiteral(n.moduleSpecifier)) return;
    const sends = changing.get(resolve(dirname(file), n.moduleSpecifier.text));
    const named = n.importClause?.namedBindings;
    if (sends && named && ts.isNamedImports(named))
      for (const e of named.elements)
        if (sends.has((e.propertyName ?? e.name).text)) out.add(e.name.text);
  });
  return out;
}

/** Of the API client's modules (`modules`: each one's path without its extension -> its source),
 * the functions each exports that send a change: a request with a changing method, made by
 * itself or by another such function it calls. */
export function changingCalls(modules: Readonly<Record<string, string>>): Map<string, Set<string>> {
  const parsed = Object.entries(modules).map(([path, source]) => {
    const sf = ts.createSourceFile(path, source, ts.ScriptTarget.Latest, true);
    return { path, sf, functions: declared(sf) };
  });
  const changing = new Map(parsed.map(({ path }) => [path, new Set<string>()]));
  let grew = true;
  while (grew) {
    grew = false;
    for (const { path, sf, functions } of parsed) {
      const sends = changing.get(path)!;
      const known = new Set([...sends, ...importedChanges(sf, `${path}.ts`, changing)]);
      for (const [name, body] of functions)
        if (!sends.has(name) && reaches(body, known, true)) {
          sends.add(name);
          known.add(name);
          grew = true;
        }
    }
  }
  return changing;
}

/** The names `sf` binds to the mutate function of a GraphQL mutation (`useMutation`). */
function mutations(sf: ts.SourceFile): Set<string> {
  const out = new Set<string>();
  const visit = (n: ts.Node): void => {
    if (
      ts.isVariableDeclaration(n) &&
      ts.isArrayBindingPattern(n.name) &&
      n.initializer !== undefined &&
      ts.isCallExpression(n.initializer) &&
      n.initializer.expression.getText() === "useMutation"
    ) {
      const first = n.name.elements[0];
      if (first && ts.isBindingElement(first) && ts.isIdentifier(first.name))
        out.add(first.name.text);
    }
    ts.forEachChild(n, visit);
  };
  visit(sf);
  return out;
}

/** Every function `sf` declares, at any depth, by its name, with its body. */
function localFunctions(sf: ts.SourceFile): Map<string, ts.Node> {
  const out = new Map<string, ts.Node>();
  const visit = (n: ts.Node): void => {
    if (ts.isFunctionDeclaration(n) && n.name && n.body) out.set(n.name.text, n.body);
    if (ts.isVariableDeclaration(n) && ts.isIdentifier(n.name) && n.initializer) {
      const init = n.initializer;
      const fn = (x: ts.Node) => ts.isArrowFunction(x) || ts.isFunctionExpression(x);
      // A function, or one handed to a hook that keeps it (useCallback).
      if (fn(init) || (ts.isCallExpression(init) && init.arguments.some(fn)))
        out.set(n.name.text, init);
    }
    ts.forEachChild(n, visit);
  };
  visit(sf);
  return out;
}

/** Whether `n` sits inside a FormFooter, whose buttons are taken as changing without a mark
 * (uiActions `changes`: `.form-footer`). */
function inFooter(n: ts.Node): boolean {
  for (let at: ts.Node | undefined = n.parent; at; at = at.parent)
    if (ts.isJsxElement(at) && at.openingElement.tagName.getText() === "FormFooter") return true;
  return false;
}

/** Every button of one component file whose press sends a change -- its onClick reaches a
 * function of the API client that does, a GraphQL mutation, or a function of the file that
 * reaches either -- and that says nothing of whether pressing it changes something. A submit
 * button, and one inside a FormFooter, are taken as changing already. */
export function unmarkedChanges(
  file: string,
  source: string,
  changing: ReadonlyMap<string, Set<string>>,
): UnmarkedRun[] {
  const sf = ts.createSourceFile(file, source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const sends = new Set([...importedChanges(sf, file, changing), ...mutations(sf)]);
  if (sends.size === 0) return [];
  const functions = localFunctions(sf);
  let grew = true;
  while (grew) {
    grew = false;
    for (const [name, body] of functions)
      if (!sends.has(name) && reaches(body, sends, false)) {
        sends.add(name);
        grew = true;
      }
  }
  const out: UnmarkedRun[] = [];
  const visit = (n: ts.Node): void => {
    const open = opening(n);
    const tag = open?.tagName.getText() ?? "";
    if (open && PRESSED.test(tag)) {
      const attrs = open.attributes.properties.filter(ts.isJsxAttribute);
      const attr = (name: string) => attrs.find((a) => a.name.getText() === name);
      const pressed = attr("onClick")?.initializer;
      const submit = attr("type")?.initializer;
      const marked = MARKS_ITSELF.has(tag) || attr(OWN_PROP[tag] ?? MARK) !== undefined;
      const submits =
        submit !== undefined && ts.isStringLiteral(submit) && submit.text === "submit";
      if (pressed && reaches(pressed, sends, false) && !marked && !submits && !inFooter(n)) {
        const line = sf.getLineAndCharacterOfPosition(n.getStart()).line + 1;
        out.push({ line, name: tag });
      }
    }
    ts.forEachChild(n, visit);
  };
  visit(sf);
  return out;
}
