// Copyright (c) 2026 Kenneth Stott
// Canary: 9e4c2a17-6b3d-4f80-a5c1-0d8e7f2b6a94
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rules 4 and 5: the dialogs of the app as the dialog inventory names them. A dialog is
// one <ModalLayout> or <FitModal> in a component's source, named by the file and the i18n key of
// its title (or, where the title is no key, its test id).

import ts from "typescript";

/** The components that open a dialog. */
const DIALOG_TAGS = new Set(["ModalLayout", "FitModal"]);
const I18N_KEY = /^[A-Za-z][\w-]*\.[\w.-]+$/;

function attr(el: ts.JsxOpeningLikeElement, name: string): ts.JsxAttribute | undefined {
  return el.attributes.properties.find(
    (a): a is ts.JsxAttribute => ts.isJsxAttribute(a) && a.name.getText() === name,
  );
}

/** The first string literal inside a node that reads as an i18n key. */
function firstKey(n: ts.Node): string | null {
  if (ts.isStringLiteral(n) || ts.isNoSubstitutionTemplateLiteral(n)) {
    return I18N_KEY.test(n.text) ? n.text : null;
  }
  let found: string | null = null;
  n.forEachChild((c) => {
    found ??= firstKey(c);
  });
  return found;
}

function literal(a: ts.JsxAttribute | undefined): string | null {
  const init = a?.initializer;
  if (init === undefined) return null;
  if (ts.isStringLiteral(init)) return init.text;
  if (ts.isJsxExpression(init) && init.expression && ts.isStringLiteral(init.expression)) {
    return init.expression.text;
  }
  return null;
}

/** The names of the dialogs a component's source draws, in order. */
export function dialogNames(source: string): string[] {
  return dialogsOf(source).map((d) => d.name);
}

/** The dialogs a component's source draws, in order, and whether each is drawn as a confirmation
 *  (ModalLayout's `confirmation`). */
export function dialogsOf(source: string): { name: string; confirmation: boolean }[] {
  const sf = ts.createSourceFile("x.tsx", source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const found: { name: string; confirmation: boolean }[] = [];
  const visit = (n: ts.Node): void => {
    if (
      (ts.isJsxOpeningElement(n) || ts.isJsxSelfClosingElement(n)) &&
      DIALOG_TAGS.has(n.tagName.getText())
    ) {
      const title = attr(n, "title")?.initializer;
      const key = title === undefined ? null : firstKey(title);
      const id = literal(attr(n, "data-testid")) ?? literal(attr(n, "testId"));
      found.push({
        name: key ?? id ?? `#${found.length + 1}`,
        confirmation: attr(n, "confirmation") !== undefined,
      });
    }
    n.forEachChild(visit);
  };
  visit(sf);
  return found;
}
