// Copyright (c) 2026 Kenneth Stott
// Canary: 28e64286-47ab-4ff7-a4c6-4a737d7b4587
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1968 (amended 2026-11-22): the rules of required fields, read off the parsed TSX of one file.
// formRequiredGuard.test.ts runs them over every component; they are here so the guard can also be
// shown to fail.
//
// - A form's primary action is never disabled by a missing or invalid field: it validates on the
//   click (useRequiredFields). It is disabled only when there is nothing to act on (`.length === 0`).
// - (REQ-2277 rule 2, maintainer 2026-11-26: a one-field prompt is a form too.) No button, in a
//   form or not, primary or not, is disabled by an empty typed value (`!x.trim()`,
//   `x.trim() === ""`, or `!x` / `x === ""` on a field's own value): its press checks it. The same
//   holds when the disabled state arrives through a component's prop: `<Star target={x.trim() ? q :
//   null} />` whose button is `disabled={target === null}`, or a wrapper that passes `disabled` on
//   (disablingProps reads which props of which components do so).
// - A field that blocks submit carries the required marker: a field a submit handler refuses while
//   empty is `required`, every field named to useRequiredFields is spread onto its control, and a
//   native select given `.native(...)` draws <RequiredMark /> in its label.

import ts from "typescript";

export type RequiredRule =
  /** A form's primary action disabled by a missing or invalid field. */
  | "primary-disabled-by-field"
  /** Any button disabled by an empty typed value. */
  | "action-disabled-by-empty-value"
  /** A field that blocks submit without the required marker. */
  | "required-unmarked";

export interface RequiredViolation {
  rule: RequiredRule;
  line: number;
  detail: string;
}

/** Names that state a field is missing or invalid: `incomplete`, `domainMissing`, `!ready`. */
const FIELD_STATE = /missing|incomplete|blank|^(ready|valid|.*Valid|.*Ready)$/i;
/** Controls whose `value` is a field the person fills in. */
const CONTROLS = new Set([
  "TextInput",
  "NumberInput",
  "PasswordInput",
  "Select",
  "Autocomplete",
  "Textarea",
  "JsonInput",
  "input",
  "select",
  "textarea",
]);

type JsxEl = ts.JsxElement | ts.JsxSelfClosingElement;

function isJsxEl(n: ts.Node): n is JsxEl {
  return ts.isJsxElement(n) || ts.isJsxSelfClosingElement(n);
}

function opening(n: JsxEl): ts.JsxOpeningElement | ts.JsxSelfClosingElement {
  return ts.isJsxElement(n) ? n.openingElement : n;
}

function tagOf(n: JsxEl): string {
  return opening(n).tagName.getText();
}

function attrNode(n: JsxEl, name: string): ts.JsxAttribute | undefined {
  for (const a of opening(n).attributes.properties) {
    if (ts.isJsxAttribute(a) && a.name.getText() === name) return a;
  }
  return undefined;
}

function attrExpr(n: JsxEl, name: string): ts.Expression | undefined {
  const a = attrNode(n, name);
  if (!a?.initializer) return undefined;
  return ts.isJsxExpression(a.initializer) ? a.initializer.expression : a.initializer;
}

const strip = (e: ts.Expression): ts.Expression => {
  let x = e;
  while (ts.isParenthesizedExpression(x) || ts.isNonNullExpression(x)) x = x.expression;
  return x;
};

const isEmptyLiteral = (e: ts.Expression) => {
  const x = strip(e);
  return (ts.isStringLiteralLike(x) && x.text === "") || x.kind === ts.SyntaxKind.NullKeyword;
};

/** `""`, `null` or `undefined`. */
const isNothing = (e: ts.Expression) => {
  const x = strip(e);
  return isEmptyLiteral(x) || (ts.isIdentifier(x) && x.text === "undefined");
};

/** `x.trim()` → `x`. */
function trimmed(e: ts.Expression): ts.Expression | undefined {
  const x = strip(e);
  if (
    ts.isCallExpression(x) &&
    ts.isPropertyAccessExpression(x.expression) &&
    x.expression.name.text === "trim"
  ) {
    return x.expression.expression;
  }
  return undefined;
}

const isName = (e: ts.Expression) =>
  ts.isIdentifier(e) || ts.isPropertyAccessExpression(e) || ts.isElementAccessExpression(e);

const parse = (fileName: string, source: string) =>
  ts.createSourceFile(fileName, source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);

/** The buttons a `disabled` reaches directly. */
const BUTTONS = ["Button", "DestructiveConfirmButton", "ActionIcon"];

/** When a component's prop disables a button inside it: while it is set (`disabled={disabled}`), or
 *  while it is empty (`disabled={target === null}`). */
type DisablesWhen = "set" | "empty";
/** Each component's props that disable a button inside it, by component name. */
export type DisablingProps = ReadonlyMap<string, ReadonlyMap<string, DisablesWhen>>;

interface ComponentSource {
  name: string;
  /** Each destructured prop, by its name in the body. */
  props: Map<string, string>;
  /** The name the other props are gathered under (`...rest`). */
  rest?: string;
  body: ts.Node;
}

/** The components of a file whose props are destructured in their parameter. */
function componentsOf(sf: ts.SourceFile): ComponentSource[] {
  const found: ComponentSource[] = [];
  const add = (
    name: string,
    fn: ts.FunctionDeclaration | ts.FunctionExpression | ts.ArrowFunction,
  ) => {
    const param = fn.parameters[0]?.name;
    if (!/^[A-Z]/.test(name) || !param || !ts.isObjectBindingPattern(param) || !fn.body) return;
    const component: ComponentSource = { name, props: new Map(), body: fn.body };
    for (const b of param.elements) {
      if (!ts.isIdentifier(b.name)) continue;
      if (b.dotDotDotToken) component.rest = b.name.text;
      else
        component.props.set(b.name.text, (b.propertyName ?? b.name).getText().replace(/["']/g, ""));
    }
    found.push(component);
  };
  const look = (n: ts.Node) => {
    if (ts.isFunctionDeclaration(n) && n.name) add(n.name.text, n);
    if (ts.isVariableDeclaration(n) && ts.isIdentifier(n.name) && n.initializer) {
      // `const X = (…) => …`, and the same inside memo(…) or forwardRef(…).
      let fn: ts.Expression = n.initializer;
      while (ts.isCallExpression(fn) && fn.arguments[0]) fn = fn.arguments[0];
      if (ts.isArrowFunction(fn) || ts.isFunctionExpression(fn)) add(n.name.text, fn);
    }
    ts.forEachChild(n, look);
  };
  look(sf);
  return found;
}

/** The props that disable a button inside each component of these sources, followed through the
 *  components that hand them on. */
export function disablingProps(sources: readonly string[]): DisablingProps {
  const components = sources.flatMap((source) => componentsOf(parse("component.tsx", source)));
  const known = new Map<string, Map<string, DisablesWhen>>(
    BUTTONS.map((tag) => [tag, new Map<string, DisablesWhen>([["disabled", "set"]])]),
  );
  let grew = true;
  const learn = (component: string, prop: string, when: DisablesWhen) => {
    const props = known.get(component) ?? new Map<string, DisablesWhen>();
    if (props.has(prop)) return;
    known.set(component, props.set(prop, when));
    grew = true;
  };

  const read = ({ name, props, rest, body }: ComponentSource) => {
    const propOf = (e: ts.Expression): string | undefined => {
      const x = strip(e);
      return ts.isIdentifier(x) ? props.get(x.text) : undefined;
    };
    /** The props a `disabled` expression turns on. */
    const disabledBy = (e: ts.Expression) => {
      const x = strip(e);
      const set = propOf(x);
      if (set) learn(name, set, "set");
      if (ts.isPrefixUnaryExpression(x) && x.operator === ts.SyntaxKind.ExclamationToken) {
        const empty = propOf(trimmed(x.operand) ?? x.operand);
        if (empty) learn(name, empty, "empty");
      }
      if (!ts.isBinaryExpression(x)) return;
      const op = x.operatorToken.kind;
      if (op === ts.SyntaxKind.BarBarToken || op === ts.SyntaxKind.AmpersandAmpersandToken) {
        disabledBy(x.left);
        disabledBy(x.right);
      } else if (
        (op === ts.SyntaxKind.EqualsEqualsEqualsToken || op === ts.SyntaxKind.EqualsEqualsToken) &&
        isNothing(x.right)
      ) {
        const empty = propOf(trimmed(x.left) ?? x.left);
        if (empty) learn(name, empty, "empty");
      }
    };
    const look = (n: ts.Node) => {
      if (isJsxEl(n)) {
        for (const [prop, when] of [...(known.get(tagOf(n)) ?? [])]) {
          const e = attrExpr(n, prop);
          if (e && when === "set") disabledBy(e);
          else if (e) {
            const handed = propOf(e);
            if (handed) learn(name, handed, "empty");
          } else if (
            rest !== undefined &&
            attrNode(n, prop) === undefined &&
            ![...props.values()].includes(prop) &&
            opening(n).attributes.properties.some(
              (a) => ts.isJsxSpreadAttribute(a) && a.expression.getText() === rest,
            )
          ) {
            learn(name, prop, when);
          }
        }
      }
      ts.forEachChild(n, look);
    };
    look(body);
  };
  while (grew) {
    grew = false;
    components.forEach(read);
  }
  return known;
}

export function checkRequiredRules(
  fileName: string,
  source: string,
  disabling: DisablingProps = new Map(),
): RequiredViolation[] {
  const sf = parse(fileName, source);
  const violations: RequiredViolation[] = [];
  const report = (rule: RequiredRule, node: ts.Node, detail: string) =>
    violations.push({
      rule,
      line: sf.getLineAndCharacterOfPosition(node.getStart()).line + 1,
      detail,
    });

  // The fields of the file: each control's `value`, by its source text.
  const fields = new Map<string, JsxEl[]>();
  let isForm = false;
  const collect = (n: ts.Node) => {
    if (isJsxEl(n)) {
      const tag = tagOf(n);
      if (tag === "FormLayout") isForm = true;
      if (CONTROLS.has(tag)) {
        const value = attrExpr(n, "value");
        if (value && isName(strip(value))) {
          const key = strip(value).getText();
          fields.set(key, [...(fields.get(key) ?? []), n]);
        }
      }
    }
    ts.forEachChild(n, collect);
  };
  collect(sf);

  /** The fields an expression treats as missing: `!x`, `!x.trim()`, `x === ""`, `x === null`,
   *  `x.trim() === ""`, and names that say a field is missing or invalid. An empty list
   *  (`x.length === 0`) is nothing to act on, not a missing field. */
  const missingFields = (e: ts.Expression): string[] => {
    const found: string[] = [];
    const look = (n: ts.Node) => {
      if (ts.isPrefixUnaryExpression(n) && n.operator === ts.SyntaxKind.ExclamationToken) {
        const inner = strip(n.operand);
        const target = trimmed(inner) ?? inner;
        if (isName(target) && fields.has(target.getText())) found.push(target.getText());
      }
      if (
        ts.isBinaryExpression(n) &&
        [ts.SyntaxKind.EqualsEqualsEqualsToken, ts.SyntaxKind.EqualsEqualsToken].includes(
          n.operatorToken.kind,
        )
      ) {
        for (const [side, other] of [
          [n.left, n.right],
          [n.right, n.left],
        ] as const) {
          if (!isEmptyLiteral(other)) continue;
          const target = trimmed(side) ?? strip(side);
          if (isName(target) && fields.has(target.getText())) found.push(target.getText());
        }
      }
      if (ts.isIdentifier(n) && FIELD_STATE.test(n.text)) {
        const p = n.parent;
        // The name itself, or a call of it: not a property of something else.
        const own = !(ts.isPropertyAccessExpression(p) && p.name === n);
        if (own) found.push(n.text);
      }
      ts.forEachChild(n, look);
    };
    look(e);
    return found;
  };

  /** The typed values an expression treats as empty: `!x.trim()` and `x.trim() === ""` on any
   *  value, and `!x` / `x === ""` on a field's own value. */
  const emptyValues = (e: ts.Expression): string[] => {
    const found: string[] = [];
    const look = (n: ts.Node) => {
      if (ts.isPrefixUnaryExpression(n) && n.operator === ts.SyntaxKind.ExclamationToken) {
        const inner = strip(n.operand);
        const trim = trimmed(inner);
        if (trim && isName(trim)) found.push(trim.getText());
        else if (isName(inner) && fields.has(inner.getText())) found.push(inner.getText());
      }
      if (
        ts.isBinaryExpression(n) &&
        [ts.SyntaxKind.EqualsEqualsEqualsToken, ts.SyntaxKind.EqualsEqualsToken].includes(
          n.operatorToken.kind,
        )
      ) {
        for (const [side, other] of [
          [n.left, n.right],
          [n.right, n.left],
        ] as const) {
          const x = strip(other);
          if (!(ts.isStringLiteralLike(x) && x.text === "")) continue;
          const trim = trimmed(side);
          if (trim && isName(trim)) found.push(trim.getText());
          else if (isName(strip(side)) && fields.has(strip(side).getText()))
            found.push(strip(side).getText());
        }
      }
      ts.forEachChild(n, look);
    };
    look(e);
    return found;
  };

  /** The typed values whose emptiness makes an expression nothing: `x.trim() ? q : null`,
   *  `x.trim() === "" ? null : q`, `x.trim() || null`, `x.trim() && q`, and `x.trim()` itself. */
  const nothingWhenEmpty = (e: ts.Expression): string[] => {
    const x = strip(e);
    /** The values a condition holds to be typed: `x.trim()`, `x` (a field), `x.trim() !== ""`. */
    const typed = (c: ts.Expression): string[] => {
      const y = strip(c);
      const trim = trimmed(y);
      if (trim) return isName(trim) ? [trim.getText()] : [];
      if (isName(y)) return fields.has(y.getText()) ? [y.getText()] : [];
      if (!ts.isBinaryExpression(y)) return [];
      const op = y.operatorToken.kind;
      if (op === ts.SyntaxKind.AmpersandAmpersandToken)
        return [...typed(y.left), ...typed(y.right)];
      const differs =
        op === ts.SyntaxKind.ExclamationEqualsEqualsToken ||
        op === ts.SyntaxKind.ExclamationEqualsToken;
      return differs && isNothing(y.right) ? typed(y.left) : [];
    };
    if (ts.isConditionalExpression(x)) {
      if (isNothing(x.whenFalse)) return typed(x.condition);
      if (isNothing(x.whenTrue)) return emptyValues(x.condition);
      return [];
    }
    if (ts.isBinaryExpression(x)) {
      const op = x.operatorToken.kind;
      if (op === ts.SyntaxKind.AmpersandAmpersandToken) return typed(x.left);
      if (op === ts.SyntaxKind.BarBarToken && isNothing(x.right)) return typed(x.left);
      return [];
    }
    return typed(x);
  };

  const checkDisabled = (what: string, node: ts.Node, e: ts.Expression | undefined) => {
    if (!e) return;
    const missing = missingFields(e);
    if (missing.length > 0) {
      report(
        "primary-disabled-by-field",
        node,
        `${what} disabled by ${missing.join(", ")}: validate on the click (useRequiredFields)`,
      );
    }
  };

  const insideAttr = (n: ts.Node, name: string): boolean => {
    for (let p = n.parent; p; p = p.parent) {
      if (ts.isJsxAttribute(p)) return p.name.getText() === name;
    }
    return false;
  };

  const isPrimaryButton = (n: JsxEl): boolean => {
    if (tagOf(n) !== "Button") return false;
    if (insideAttr(n, "action")) return true;
    const type = attrExpr(n, "type");
    if (type && ts.isStringLiteralLike(type) && type.text === "submit") return true;
    const variant = attrExpr(n, "variant");
    const filled =
      variant === undefined || (ts.isStringLiteralLike(variant) && variant.text === "filled");
    return isForm && filled;
  };

  // What useRequiredFields is given, and which of its fields are spread onto a control.
  const declared = new Map<string, ts.Node>();
  const spread = new Set<string>();
  // The names useRequiredFields' result is bound to, and whether one is handed to a component that
  // spreads its fields itself (whose own file is held to the native-select marker).
  const hooks = new Set<string>();
  let delegated = false;
  const declare = (obj: ts.Expression) => {
    const x = strip(obj);
    if (ts.isObjectLiteralExpression(x)) {
      for (const p of x.properties) {
        if (ts.isPropertyAssignment(p) || ts.isShorthandPropertyAssignment(p)) {
          declared.set(p.name.getText(), p);
        } else if (ts.isSpreadAssignment(p)) {
          declare(p.expression);
        }
      }
    } else if (ts.isConditionalExpression(x)) {
      declare(x.whenTrue);
      declare(x.whenFalse);
    }
  };

  const visit = (n: ts.Node) => {
    if (ts.isCallExpression(n)) {
      const callee = n.expression.getText();
      if (callee === "useRequiredFields" && n.arguments[0]) {
        declare(n.arguments[0]);
        if (ts.isVariableDeclaration(n.parent) && ts.isIdentifier(n.parent.name)) {
          hooks.add(n.parent.name.text);
        }
      }
      if (
        ts.isPropertyAccessExpression(n.expression) &&
        ["field", "native"].includes(n.expression.name.text) &&
        n.arguments[0] &&
        ts.isStringLiteralLike(n.arguments[0])
      ) {
        spread.add(n.arguments[0].text);
        if (n.expression.name.text === "native") {
          // A native select draws its marker in its label: <label>Text<RequiredMark /><select …>.
          const label = (() => {
            for (let p = n.parent; p; p = p.parent) {
              if (ts.isJsxElement(p) && tagOf(p) === "label") return p;
            }
            return undefined;
          })();
          const marked = label !== undefined && /<RequiredMark\s*\/>/.test(label.getText());
          if (!marked) {
            report(
              "required-unmarked",
              n,
              `a native select given .native("${n.arguments[0].text}") without <RequiredMark /> in its label`,
            );
          }
        }
      }
    }
    if (ts.isJsxAttribute(n) && n.initializer && ts.isJsxExpression(n.initializer)) {
      const e = n.initializer.expression;
      if (e && ts.isIdentifier(e) && hooks.has(e.text)) delegated = true;
    }
    if (isJsxEl(n)) {
      const tag = tagOf(n);
      if (tag === "SaveButton") checkDisabled("<SaveButton>", n, attrExpr(n, "disabled"));
      if (isPrimaryButton(n)) checkDisabled("the primary <Button>", n, attrExpr(n, "disabled"));
      else if (BUTTONS.includes(tag)) {
        const disabled = attrExpr(n, "disabled");
        const empty = disabled ? emptyValues(disabled) : [];
        if (empty.length > 0) {
          report(
            "action-disabled-by-empty-value",
            n,
            `<${tag}> disabled by empty ${empty.join(", ")}: check it on the press (useRequiredFields)`,
          );
        }
      }
      // A component that disables a button inside it by this prop (SaveButton has its own check).
      if (!BUTTONS.includes(tag) && tag !== "SaveButton") {
        for (const [prop, when] of disabling.get(tag) ?? []) {
          const e = attrExpr(n, prop);
          const empty = !e ? [] : when === "set" ? emptyValues(e) : nothingWhenEmpty(e);
          if (empty.length > 0) {
            report(
              "action-disabled-by-empty-value",
              n,
              `<${tag}> disabled through its ${prop} by empty ${empty.join(", ")}: check it on the press (useRequiredFields)`,
            );
          }
        }
      }
      if (tag === "FormFooter") {
        const props = attrExpr(n, "saveProps");
        if (props && ts.isObjectLiteralExpression(strip(props))) {
          for (const p of (strip(props) as ts.ObjectLiteralExpression).properties) {
            if (ts.isPropertyAssignment(p) && p.name.getText() === "disabled") {
              checkDisabled("<FormFooter>'s Save", p, p.initializer);
            }
          }
        }
      }
    }
    // A submit handler that refuses an empty field: that field blocks submit, so it is marked.
    if (ts.isIfStatement(n)) {
      // It says why: an error set, not a bare return (an effect waiting for its inputs).
      const refuses = /\bset\w*(Error|Problem)\(/.test(n.thenStatement.getText());
      if (refuses) {
        for (const name of missingFields(n.expression)) {
          for (const control of fields.get(name) ?? []) {
            const marked =
              attrNode(control, "required") !== undefined ||
              /\.(field|native)\(/.test(opening(control).getText());
            if (!marked) {
              report(
                "required-unmarked",
                control,
                `<${tagOf(control)} value={${name}}> blocks submit (line ${
                  sf.getLineAndCharacterOfPosition(n.getStart()).line + 1
                }) without \`required\``,
              );
            }
          }
        }
      }
    }
    ts.forEachChild(n, visit);
  };
  visit(sf);

  for (const [name, node] of declared) {
    if (!spread.has(name) && !delegated) {
      report(
        "required-unmarked",
        node,
        `required field "${name}" is never spread onto its control (.field / .native)`,
      );
    }
  }
  // One report per line and rule: a field refused by several checks is one finding.
  const seen = new Set<string>();
  return violations
    .filter((v) => {
      const key = `${v.rule}:${v.line}`;
      if (seen.has(key)) return false;
      seen.add(key);
      return true;
    })
    .sort((a, b) => a.line - b.line);
}
