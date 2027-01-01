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
const MARKS_ITSELF = new Set(["DestructiveConfirmButton", "StopButton", "CancelButton"]);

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

/** Whether the identifier `id` reads a name in scope: not a member's or a property's name, nor
 * one a declaration binds. */
function isReference(id: ts.Identifier): boolean {
  const p = id.parent;
  if (ts.isPropertyAccessExpression(p) && p.name === id) return false;
  if ((ts.isPropertyAssignment(p) || ts.isMethodDeclaration(p)) && p.name === id) return false;
  if (ts.isBindingElement(p) && p.propertyName === id) return false;
  if (ts.isJsxAttribute(p)) return false;
  if (
    (ts.isVariableDeclaration(p) ||
      ts.isFunctionDeclaration(p) ||
      ts.isParameter(p) ||
      ts.isBindingElement(p)) &&
    p.name === id
  )
    return false;
  return true;
}

/** Whether `node` holds a name of `names`, or a string naming a changing method (not one a type
 * names: `method: "GET" | "POST"`). */
function reaches(node: ts.Node, names: Set<string>, methods: boolean): boolean {
  let found = false;
  const visit = (n: ts.Node): void => {
    if (found || ts.isTypeNode(n)) return;
    if (ts.isIdentifier(n) && names.has(n.text) && isReference(n)) found = true;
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

/** Of the app's modules (`modules`: each one's path without its extension -> its source), the
 * functions each exports that send a change: a request with a changing method, made by itself or
 * by another such function it calls. `tsx` names the modules whose file is .tsx. */
export function changingCalls(
  modules: Readonly<Record<string, string>>,
  tsx: ReadonlySet<string> = new Set(),
): Map<string, Set<string>> {
  const parsed = Object.entries(modules).map(([path, source]) => {
    const kind = tsx.has(path) ? ts.ScriptKind.TSX : ts.ScriptKind.TS;
    const sf = ts.createSourceFile(path, source, ts.ScriptTarget.Latest, true, kind);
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

// -- what sends a change through a hook, an inline request or a handler handed down (review 3) ----

/** What a scope knows sends a change: names that do when called, and objects with members that do. */
interface Sends {
  names: Set<string>;
  /** An object's name -> the members of it that send a change when called. */
  members: Map<string, Set<string>>;
}

/** What a hook gives that sends a change: a member's name, an element's index, or `*` when the
 * value it returns sends one itself. */
type HookSends = Set<string>;

/** The hooks of the app's own modules (each one's path without its extension -> hook -> what of
 * its value sends a change), and what a GraphQL mutation hook gives: its first element. */
export type Hooks = ReadonlyMap<string, ReadonlyMap<string, HookSends>>;
const BUILTIN_HOOKS: ReadonlyMap<string, HookSends> = new Map([["useMutation", new Set(["0"])]]);

/** Whether `node` sends a change in `scope`: it names one of its names, a member that sends of
 * one of its objects, or (with `inline`) makes a request with a changing method of its own. */
function sendsIn(node: ts.Node, scope: Sends, inline = true): boolean {
  let found = false;
  const visit = (n: ts.Node): void => {
    if (found || ts.isTypeNode(n)) return;
    if (ts.isIdentifier(n) && scope.names.has(n.text) && isReference(n)) found = true;
    else if (
      ts.isPropertyAccessExpression(n) &&
      ts.isIdentifier(n.expression) &&
      scope.members.get(n.expression.text)?.has(n.name.text)
    )
      found = true;
    else if (
      inline &&
      ts.isPropertyAssignment(n) &&
      n.name.getText() === "method" &&
      (ts.isStringLiteralLike(n.initializer)
        ? CHANGING.test(n.initializer.text)
        : requestOptions(n.parent) && reaches(n.initializer, new Set(), true))
    )
      found = true;
    else ts.forEachChild(n, visit);
  };
  visit(node);
  return found;
}

/** Whether `node` is the options of a request (`fetch(url, { method })`, `request(...)`): there a
 * method picked by a condition (`isNew ? "POST" : "PUT"`) counts, not in an object of any call. */
function requestOptions(node: ts.Node): boolean {
  const call = node.parent;
  if (!ts.isCallExpression(call)) return false;
  const callee = ts.isPropertyAccessExpression(call.expression)
    ? call.expression.name
    : call.expression;
  return ts.isIdentifier(callee) && /fetch|request/i.test(callee.text);
}

const unwrapped = (e: ts.Expression): ts.Expression =>
  ts.isParenthesizedExpression(e) || ts.isAsExpression(e) || ts.isAwaitExpression(e)
    ? unwrapped(e.expression)
    : e;

/** The hooks `sf` may call, by the names it calls them: the ones it imports from `hooks`, the ones
 * it declares itself (`own`), and the mutation hook. */
function hooksOf(
  sf: ts.SourceFile,
  file: string,
  hooks: Hooks,
  own?: string,
): Map<string, HookSends> {
  const out = new Map(BUILTIN_HOOKS);
  if (own !== undefined) for (const [name, gives] of hooks.get(own) ?? []) out.set(name, gives);
  sf.forEachChild((n) => {
    if (!ts.isImportDeclaration(n) || !ts.isStringLiteral(n.moduleSpecifier)) return;
    const module = hooks.get(resolve(dirname(file), n.moduleSpecifier.text));
    const named = n.importClause?.namedBindings;
    if (module && named && ts.isNamedImports(named))
      for (const e of named.elements) {
        const gives = module.get((e.propertyName ?? e.name).text);
        if (gives) out.set(e.name.text, gives);
      }
  });
  return out;
}

/** Adds to `scope` what `root` binds from a call of a hook of `hooks` that sends a change:
 * `const { save } = useX()`, `const [save] = useMutation(Q)`, `const x = useX()` (then `x.save`). */
function bindHooks(
  root: ts.Node,
  hooks: ReadonlyMap<string, HookSends>,
  scope: Sends,
  skip: (n: ts.Node) => boolean = () => false,
): void {
  const visit = (n: ts.Node): void => {
    if (skip(n)) return;
    if (ts.isVariableDeclaration(n) && n.initializer !== undefined) {
      const call = unwrapped(n.initializer);
      const gives = ts.isCallExpression(call) ? hooks.get(call.expression.getText()) : undefined;
      if (gives !== undefined) {
        if (ts.isObjectBindingPattern(n.name)) {
          for (const e of n.name.elements)
            if (ts.isIdentifier(e.name) && gives.has((e.propertyName ?? e.name).getText()))
              scope.names.add(e.name.text);
        } else if (ts.isArrayBindingPattern(n.name)) {
          n.name.elements.forEach((e, i) => {
            if (ts.isBindingElement(e) && ts.isIdentifier(e.name) && gives.has(String(i)))
              scope.names.add(e.name.text);
          });
        } else {
          if (gives.has("*")) scope.names.add(n.name.text);
          scope.members.set(n.name.text, new Set(gives));
        }
      }
    }
    ts.forEachChild(n, visit);
  };
  visit(root);
}

/** Grows `scope` with each function of `functions` that sends a change in it. */
function grow(scope: Sends, functions: ReadonlyMap<string, ts.Node>): void {
  let grew = true;
  while (grew) {
    grew = false;
    for (const [name, body] of functions)
      if (!scope.names.has(name) && sendsIn(body, scope)) {
        scope.names.add(name);
        grew = true;
      }
  }
}

/** A function-like node's body, and the expressions it returns (not those of a function inside). */
function returned(fn: ts.Node): ts.Expression[] {
  if (ts.isArrowFunction(fn) && !ts.isBlock(fn.body)) return [fn.body];
  const out: ts.Expression[] = [];
  const visit = (n: ts.Node): void => {
    if (n !== fn && ts.isFunctionLike(n)) return;
    if (ts.isReturnStatement(n) && n.expression) out.push(n.expression);
    ts.forEachChild(n, visit);
  };
  visit(fn);
  return out;
}

/** What of the value `fn` returns sends a change in `scope`, with `hooks` the hooks it calls. */
function returnedSends(
  fn: ts.Node,
  scope: Sends,
  hooks: ReadonlyMap<string, HookSends>,
): HookSends {
  const out = new Set<string>();
  for (const given of returned(fn)) {
    const e = unwrapped(given);
    if (ts.isObjectLiteralExpression(e)) {
      for (const p of e.properties) {
        if (ts.isShorthandPropertyAssignment(p)) {
          if (scope.names.has(p.name.text)) out.add(p.name.text);
        } else if (ts.isSpreadAssignment(p)) {
          const spread = unwrapped(p.expression);
          if (ts.isIdentifier(spread))
            for (const m of scope.members.get(spread.text) ?? []) out.add(m);
        } else if (p.name !== undefined && sendsIn(p, scope)) out.add(p.name.getText());
      }
    } else if (ts.isArrayLiteralExpression(e)) {
      e.elements.forEach((el, i) => {
        if (sendsIn(el, scope)) out.add(String(i));
      });
    } else if (ts.isCallExpression(e) && hooks.has(e.expression.getText())) {
      for (const m of hooks.get(e.expression.getText())!) out.add(m);
    } else if (ts.isIdentifier(e) && scope.members.has(e.text)) {
      for (const m of scope.members.get(e.text)!) out.add(m);
      if (scope.names.has(e.text)) out.add("*");
    } else if (sendsIn(e, scope)) out.add("*");
  }
  return out;
}

/** The members of the object literal `e` that send a change in `scope`: its own properties and
 * methods that do, and those of an object it spreads (review 4: an agent page's handlers, carried
 * in one object prop). */
function objectSends(e: ts.ObjectLiteralExpression, scope: Sends): Set<string> {
  const out = new Set<string>();
  for (const p of e.properties) {
    if (ts.isShorthandPropertyAssignment(p)) {
      if (scope.names.has(p.name.text)) out.add(p.name.text);
    } else if (ts.isSpreadAssignment(p)) {
      const spread = unwrapped(p.expression);
      if (ts.isIdentifier(spread)) for (const m of scope.members.get(spread.text) ?? []) out.add(m);
    } else if (p.name !== undefined && sendsIn(p, scope)) out.add(p.name.getText());
  }
  return out;
}

/** Adds to `scope` each object `root` declares whose members send a change: `const of = { onSave:
 * save }`, then `of.onSave`. */
function bindObjects(root: ts.Node, scope: Sends): boolean {
  let grew = false;
  const visit = (n: ts.Node): void => {
    if (ts.isVariableDeclaration(n) && ts.isIdentifier(n.name) && n.initializer !== undefined) {
      const e = unwrapped(n.initializer);
      if (ts.isObjectLiteralExpression(e)) {
        const sends = objectSends(e, scope);
        const had = scope.members.get(n.name.text)?.size ?? 0;
        if (sends.size > had) {
          scope.members.set(n.name.text, sends);
          grew = true;
        }
      }
    }
    ts.forEachChild(n, visit);
  };
  visit(root);
  return grew;
}

/** The function of a top-level declaration's initializer: itself, or the one handed to a wrapper
 * (memo, forwardRef, useCallback). */
function functionOf(e: ts.Node | undefined): ts.SignatureDeclaration | undefined {
  if (e === undefined) return undefined;
  if (ts.isFunctionDeclaration(e) || ts.isArrowFunction(e) || ts.isFunctionExpression(e)) return e;
  if (ts.isCallExpression(e)) return functionOf(e.arguments.find((a) => functionOf(a)));
  if (ts.isParenthesizedExpression(e) || ts.isAsExpression(e)) return functionOf(e.expression);
  return undefined;
}

/** Each function `sf` declares at its top, by its name: a component, a hook or a helper. */
function units(sf: ts.SourceFile): Map<string, ts.SignatureDeclaration> {
  const out = new Map<string, ts.SignatureDeclaration>();
  for (const [name, node] of declared(sf)) {
    const fn = functionOf(node);
    if (fn) out.set(name, fn);
  }
  return out;
}

/** The scopes of `sf`, one per function it declares at its top: what sends a change inside it.
 * Each holds what the file imports that does (`imported`), the file's top functions that do, and
 * what the function itself binds from a hook of `callable` or is handed (`handed`), with the
 * functions it declares inside that reach any of these. */
function scopesOf(
  sf: ts.SourceFile,
  imported: Set<string>,
  callable: ReadonlyMap<string, HookSends>,
  handed: (name: string, fn: ts.SignatureDeclaration) => Sends | undefined = () => undefined,
): { top: Sends; at: (n: ts.Node) => Sends; units: Map<string, ts.SignatureDeclaration> } {
  const tops = units(sf);
  const owners = new Map([...tops].map(([name, fn]) => [fn as ts.Node, name]));
  const ownerOf = (n: ts.Node): ts.Node | undefined => {
    for (let at: ts.Node | undefined = n; at; at = at.parent) if (owners.has(at)) return at;
    return undefined;
  };
  const top: Sends = { names: new Set(imported), members: new Map() };
  // What the file binds at its top, outside every function of it.
  bindHooks(sf, callable, top, (n) => owners.has(n));
  // A component is drawn, never called: only the file's other functions send by being called.
  grow(top, new Map([...tops].filter(([name]) => !/^[A-Z]/.test(name))));
  const inner = localFunctions(sf);
  const scopes = new Map<ts.Node | undefined, Sends>([[undefined, top]]);
  const at = (n: ts.Node): Sends => {
    const unit = ownerOf(n);
    if (!scopes.has(unit)) {
      const name = owners.get(unit!)!;
      const fn = unit as ts.SignatureDeclaration;
      const given = handed(name, fn);
      const scope: Sends = {
        names: new Set([...top.names, ...(given?.names ?? [])]),
        members: new Map([...top.members, ...(given?.members ?? [])]),
      };
      bindHooks(unit!, callable, scope);
      const own = new Map([...inner].filter(([, body]) => ownerOf(body) === unit));
      do grow(scope, own);
      while (bindObjects(unit!, scope));
      scopes.set(unit, scope);
    }
    return scopes.get(unit)!;
  };
  return { top, at, units: tops };
}

/** Of the hook modules (`modules`: each one's path without its extension -> its source), what each
 * hook's value holds that sends a change: through the API client (`changing`), a GraphQL mutation,
 * a request it makes itself with a changing method, or another such hook. `tsx` names the modules
 * whose file is .tsx, parsed with JSX. */
export function changingHooks(
  modules: Readonly<Record<string, string>>,
  changing: ReadonlyMap<string, Set<string>>,
  tsx: ReadonlySet<string> = new Set(),
): Map<string, Map<string, HookSends>> {
  const parsed = Object.entries(modules).map(([path, source]) => {
    const kind = tsx.has(path) ? ts.ScriptKind.TSX : ts.ScriptKind.TS;
    const sf = ts.createSourceFile(path, source, ts.ScriptTarget.Latest, true, kind);
    return { path, sf };
  });
  const out = new Map(parsed.map(({ path }) => [path, new Map<string, HookSends>()]));
  let grew = true;
  while (grew) {
    grew = false;
    for (const { path, sf } of parsed) {
      const file = `${path}.ts`;
      const callable = hooksOf(sf, file, out, path);
      const { at, units: tops } = scopesOf(sf, importedChanges(sf, file, changing), callable);
      for (const [name, fn] of tops) {
        if (!/^use[A-Z]/.test(name)) continue;
        const gives = returnedSends(fn, at(fn), callable);
        const had = out.get(path)!.get(name);
        if (gives.size > (had?.size ?? 0)) {
          out.get(path)!.set(name, gives);
          grew = true;
        }
      }
    }
  }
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

/** Controls whose change a person makes by choosing or switching: one that saves the change itself
 * says so (uiActions asks before such a change outside a form, and inside one only when marked). */
const CONTROLS =
  /^(Switch|Checkbox|Radio|Chip|Select|MultiSelect|NativeSelect|SegmentedControl|TagsInput|Autocomplete|(Checkbox|Radio|Chip|Switch)\.Group)$/;

/** The app as the change rule reads it: what the API client, the hooks, and each component's
 * props send. */
export interface ChangeSources {
  changing: ReadonlyMap<string, Set<string>>;
  hooks: Hooks;
  /** Each component module's path without its extension -> component (`default` for its default
   * export) -> the props handed to it that send a change. */
  props: ReadonlyMap<string, ReadonlyMap<string, Set<string>>>;
}

/** A prop that sends a change, handed to a component of a module (path without extension). */
interface Handed {
  module: string;
  component: string;
  prop: string;
  /** Where it is handed: the file and line. */
  at: string;
}

/** The names of `sf`'s top functions that are components it exports as its default. */
function defaultExports(sf: ts.SourceFile): Set<string> {
  const out = new Set<string>();
  sf.forEachChild((n) => {
    if (
      ts.isFunctionDeclaration(n) &&
      n.name &&
      n.modifiers?.some((m) => m.kind === ts.SyntaxKind.DefaultKeyword)
    )
      out.add(n.name.text);
    if (ts.isExportAssignment(n) && ts.isIdentifier(n.expression)) out.add(n.expression.text);
  });
  return out;
}

/** Where each component `sf` renders comes from: a relative import's module (resolved by
 * `resolveModule`) and name there, or this module for one it declares. */
function componentImports(
  sf: ts.SourceFile,
  file: string,
  resolveModule: (spec: string) => string | undefined,
): Map<string, { module: string; component: string }> {
  const out = new Map<string, { module: string; component: string }>();
  sf.forEachChild((n) => {
    if (!ts.isImportDeclaration(n) || !ts.isStringLiteral(n.moduleSpecifier)) return;
    if (!n.moduleSpecifier.text.startsWith(".")) return;
    const module = resolveModule(resolve(dirname(file), n.moduleSpecifier.text));
    if (module === undefined) return;
    const clause = n.importClause;
    if (clause?.name) out.set(clause.name.text, { module, component: "default" });
    const named = clause?.namedBindings;
    if (named && ts.isNamedImports(named))
      for (const e of named.elements)
        out.set(e.name.text, { module, component: (e.propertyName ?? e.name).text });
  });
  return out;
}

export interface ChangeFile {
  /** The path of the file. */
  file: string;
  sf: ts.SourceFile;
}

export function parseChangeFile(file: string, source: string): ChangeFile {
  return {
    file,
    sf: ts.createSourceFile(file, source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX),
  };
}

/** An attribute of an element, as it is written or as an object spread into it gives it. */
interface Attr {
  name: string;
  value: ts.Node | undefined;
}

/** The members that send a change of what an attribute hands (`of={of}`, `of={{ ...of, x }}`),
 * as `scope` knows them: an object prop carries the handlers in it (review 4). */
function handedMembers(value: ts.Node, scope: Sends): Set<string> {
  const e = ts.isJsxExpression(value) && value.expression ? unwrapped(value.expression) : undefined;
  if (e === undefined) return new Set();
  if (ts.isIdentifier(e)) return new Set(scope.members.get(e.text) ?? []);
  if (ts.isObjectLiteralExpression(e)) return objectSends(e, scope);
  return new Set();
}

/** One component file read by the change rule: its buttons and controls that send a change and
 * say nothing of it, and the props it hands to components that send one. */
function readChanges(
  { file, sf }: ChangeFile,
  sources: ChangeSources,
  resolveModule: (spec: string) => string | undefined,
): { unmarked: UnmarkedRun[]; handed: Handed[] } {
  const self = file.replace(/\.(ts|tsx)$/, "");
  const handedHere = sources.props.get(self);
  const defaults = defaultExports(sf);
  /** The props handed to the component `name` (`fn`) that send a change, as it names them. */
  const handed = (name: string, fn: ts.SignatureDeclaration): Sends | undefined => {
    const props = new Set([
      ...(handedHere?.get(name) ?? []),
      ...(defaults.has(name) ? (handedHere?.get("default") ?? []) : []),
    ]);
    const param = fn.parameters[0]?.name;
    if (!props.size || param === undefined) return undefined;
    const given: Sends = { names: new Set(), members: new Map() };
    /** The members of the prop `name` handed that send: `of.onSave` hands `of`'s `onSave`. */
    const membersOf = (name: string) =>
      new Set(
        [...props].filter((p) => p.startsWith(`${name}.`)).map((p) => p.slice(name.length + 1)),
      );
    if (ts.isObjectBindingPattern(param)) {
      for (const e of param.elements) {
        if (!ts.isIdentifier(e.name)) continue;
        const prop = (e.propertyName ?? e.name).getText();
        if (props.has(prop)) given.names.add(e.name.text);
        const members = membersOf(prop);
        if (members.size) given.members.set(e.name.text, members);
      }
    } else if (ts.isIdentifier(param))
      given.members.set(param.text, new Set([...props].filter((p) => !p.includes("."))));
    return given;
  };
  const { at: scopeAt, units: tops } = scopesOf(
    sf,
    importedChanges(sf, file, sources.changing),
    hooksOf(sf, file, sources.hooks, self),
    handed,
  );
  const imported = componentImports(sf, file, resolveModule);
  for (const name of tops.keys())
    if (/^[A-Z]/.test(name)) imported.set(name, { module: self, component: name });
  const rendered = new Map([...imported].map(([tag, from]) => [tag, [from]]));
  // A component picked from a map the file declares (`const Draw = BLOCKS[block.widget]`): what is
  // handed to it is handed to every component of the map (review 4).
  const maps = new Map<string, { module: string; component: string }[]>();
  for (const [name, node] of declared(sf)) {
    const e = unwrapped(node as ts.Expression);
    if (!ts.isObjectLiteralExpression(e)) continue;
    const of = e.properties.flatMap((p) => {
      const value = ts.isPropertyAssignment(p)
        ? p.initializer
        : ts.isShorthandPropertyAssignment(p)
          ? p.name
          : undefined;
      const from = value && ts.isIdentifier(value) ? imported.get(value.text) : undefined;
      return from ? [from] : [];
    });
    if (of.length) maps.set(name, of);
  }
  const picked = (n: ts.Node): void => {
    if (ts.isVariableDeclaration(n) && ts.isIdentifier(n.name) && n.initializer) {
      const e = unwrapped(n.initializer);
      if (ts.isElementAccessExpression(e) && ts.isIdentifier(e.expression)) {
        const of = maps.get(e.expression.text);
        if (of) rendered.set(n.name.text, of);
      }
    }
    ts.forEachChild(n, picked);
  };
  picked(sf);

  /** The object `sf` declares as `name`, nearest to `at`: what a spread of it gives an element. */
  const objectNamed = (name: string): ts.ObjectLiteralExpression | undefined => {
    let found: ts.ObjectLiteralExpression | undefined;
    const visit = (n: ts.Node): void => {
      if (found) return;
      if (ts.isVariableDeclaration(n) && ts.isIdentifier(n.name) && n.name.text === name) {
        const e = n.initializer && unwrapped(n.initializer);
        if (e && ts.isObjectLiteralExpression(e)) found = e;
      }
      ts.forEachChild(n, visit);
    };
    visit(sf);
    return found;
  };
  /** An element's attributes, with those an object spread into it gives (`{...typed}`). */
  const attributesOf = (open: ts.JsxOpeningLikeElement): Attr[] =>
    open.attributes.properties.flatMap((a): Attr[] => {
      if (ts.isJsxAttribute(a)) return [{ name: a.name.getText(), value: a.initializer }];
      const spread = unwrapped(a.expression);
      const object = ts.isIdentifier(spread) ? objectNamed(spread.text) : undefined;
      const literal = ts.isObjectLiteralExpression(spread) ? spread : object;
      return (literal?.properties ?? []).flatMap((p): Attr[] => {
        if (ts.isShorthandPropertyAssignment(p)) return [{ name: p.name.text, value: p.name }];
        if (!ts.isPropertyAssignment(p)) return [];
        const name = ts.isStringLiteral(p.name) ? p.name.text : p.name.getText();
        return [{ name, value: p.initializer }];
      });
    });

  const unmarked: UnmarkedRun[] = [];
  const handing: Handed[] = [];
  const visit = (n: ts.Node): void => {
    const open = opening(n);
    if (open) {
      const tag = open.tagName.getText();
      const attrs = attributesOf(open);
      const attr = (name: string) => attrs.find((a) => a.name === name);
      const marked = MARKS_ITSELF.has(tag) || attr(OWN_PROP[tag] ?? MARK) !== undefined;
      const scope = attrs.some((a) => a.value) ? scopeAt(n) : undefined;
      const sends = (name: string) => {
        const given = attr(name)?.value;
        return given !== undefined && scope !== undefined && sendsIn(given, scope);
      };
      const submit = attr("type")?.value;
      const submits =
        submit !== undefined && ts.isStringLiteral(submit) && submit.text === "submit";
      const line = () => sf.getLineAndCharacterOfPosition(n.getStart()).line + 1;
      // A button of the app's own that says whether it changes something, here, carries the
      // mark to the page itself: what it is handed is not followed into it.
      const said = PRESSED.test(tag) && (marked || submits || inFooter(n));
      if (PRESSED.test(tag) && sends("onClick") && !said)
        unmarked.push({ line: line(), name: tag });
      else if (CONTROLS.test(tag) && sends("onChange") && !marked)
        unmarked.push({ line: line(), name: tag });
      // A field that saves what it holds when it is left (review 4): Polly asks before she
      // fills one only when it says so.
      else if (sends("onBlur") && !marked) unmarked.push({ line: line(), name: tag });
      const from = rendered.get(tag);
      if (from !== undefined && scope !== undefined && !said)
        for (const a of attrs) {
          if (a.value === undefined) continue;
          const at = `${file}:${line()}`;
          const props = sendsIn(a.value, scope)
            ? [a.name]
            : [...handedMembers(a.value, scope)].map((m) => `${a.name}.${m}`);
          for (const prop of props) for (const f of from) handing.push({ ...f, prop, at });
        }
    }
    ts.forEachChild(n, visit);
  };
  visit(sf);
  return { unmarked, handed: handing };
}

/** The props handed to each component that send a change, across `files`, through as many hands
 * as they pass: a handler a page hands a row, which hands it to its button. */
export function handedProps(
  files: readonly ChangeFile[],
  sources: Omit<ChangeSources, "props">,
  resolveModule: (spec: string) => string | undefined,
  where?: Map<string, string>,
): Map<string, Map<string, Set<string>>> {
  const props = new Map<string, Map<string, Set<string>>>();
  let grew = true;
  while (grew) {
    grew = false;
    for (const f of files)
      for (const { module, component, prop, at } of readChanges(
        f,
        { ...sources, props },
        resolveModule,
      ).handed) {
        if (!props.has(module)) props.set(module, new Map());
        const of = props.get(module)!;
        if (!of.has(component)) of.set(component, new Set());
        if (!of.get(component)!.has(prop)) {
          of.get(component)!.add(prop);
          where?.set(`${module} ${component} ${prop}`, at);
          grew = true;
        }
      }
  }
  return props;
}

/** Every button of one component file whose press sends a change -- its onClick reaches a
 * function of the API client that does, a GraphQL mutation, a hook's function that does, a
 * request with a changing method, a prop handed to it that does, or a function of the file that
 * reaches any of these -- and every control whose change does, that says nothing of whether it
 * changes something. A submit button, and one inside a FormFooter, are taken as changing already. */
export function unmarkedChanges(
  file: string,
  source: string,
  sources: ChangeSources,
  resolveModule: (spec: string) => string | undefined = () => undefined,
): UnmarkedRun[] {
  return readChanges(parseChangeFile(file, source), sources, resolveModule).unmarked;
}
