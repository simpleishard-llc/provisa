// Copyright (c) 2026 Kenneth Stott
// Canary: 4cf378ec-0428-4a78-9592-578c9e5b9694
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

/**
 * REQ-2115: Polly operating the screen in the user's browser, one step at a time, as the user
 * would: fill a field, choose an option, press a button, or show an element (a list scrolled
 * through end to end). The steps ride her navigate tool (clientTools.ts): the route first, then
 * these on the screen it opens. Each step acts on the page's own elements through the same DOM
 * events a person's input raises, so the page's own validation, requests and permission checks
 * apply unchanged.
 *
 * An element is named by its test id or by its accessible role and name, never guessed: one the
 * screen does not have, or has more than one of, is answered back by name. A press that changes
 * something (a form's Save or action, a submit, a step she marks `changes`) waits for the user's
 * yes in the conversation; so does a choice, or a press on a switch or a check box, outside a form,
 * unless the control says it changes nothing. So does filling a field that saves what it holds
 * when it is left (it says it changes something): she asks before she types into it.
 */

import "./uiActions.css";
import { codeFieldOf, readCodeField, replaceCodeFieldText } from "./codeFields";
import { pickerOf, selectedLabels, type PickerState } from "./pickers";

/** An element by its test id, `within` the one element with another test id when the screen has
 * several (each object's tag chips are inside its own tag control); or by its role and name. */
export type UiTarget = { testId: string; within?: string } | { role: string; name: string };

export type UiAction =
  | { do: "fill"; target: UiTarget; value: string }
  /** One option, or on a picker that holds several, a list of options to add to what it holds. */
  | { do: "choose"; target: UiTarget; option: string | string[] }
  | { do: "press"; target: UiTarget; changes?: boolean }
  | { do: "show"; target: UiTarget };

export interface UiActionContext {
  /** The user's yes or no in the conversation for a press that changes something. */
  confirm: (question: string) => Promise<boolean>;
  /** How long a step lets itself be seen; 0 in tests. */
  paceMs: number;
  /** How long a step waits for its element to appear (a screen still mounting). */
  waitMs: number;
  /** Stops the steps between one and the next (a tour left while they run). */
  signal?: AbortSignal;
}

export interface UiActionsResult {
  success: boolean;
  /** One line per step taken, the last naming why the steps stopped when they did. */
  steps: string[];
}

const HIGHLIGHT = "polly-acting";

const sleep = (ms: number) => new Promise<void>((r) => setTimeout(r, ms));

/** What a target is: `element with test id "x"`, `button named "Save"`. */
function targetNoun(target: UiTarget): string {
  if (!("testId" in target)) return `${target.role} named "${target.name}"`;
  const inside = target.within ? ` within "${target.within}"` : "";
  return `element with test id "${target.testId}"${inside}`;
}

/** How a target reads in a step's report. */
export function describeTarget(target: UiTarget): string {
  return `the ${targetNoun(target)}`;
}

function normalized(text: string | null | undefined): string {
  return (text ?? "").replace(/\s+/g, " ").trim().toLowerCase();
}

export function hidden(el: Element): boolean {
  return el.closest("[hidden], [aria-hidden='true'], [inert]") !== null;
}

/** The elements of each role an element is named by: its tag's implicit role, or its own. */
const ROLE_SELECTORS: Record<string, string> = {
  button: "button, [role='button'], input[type='button'], input[type='submit']",
  textbox:
    "textarea, [role='textbox'], input:not([type]):not([aria-haspopup]), " +
    "input[type='text']:not([aria-haspopup]), input[type='email'], input[type='url'], " +
    "input[type='password'], input[type='search']:not([aria-haspopup]), input[type='number']",
  combobox: "[role='combobox'], select, input[aria-haspopup='listbox']",
  checkbox: "input[type='checkbox'], [role='checkbox']",
  radio: "input[type='radio'], [role='radio']",
  switch: "[role='switch']",
  option: "[role='option'], option",
  tab: "[role='tab']",
  link: "a[href], [role='link']",
};

/** The fields a label may wrap: they name nothing of the label (a select's options are its
 * choices, not its name). */
const CONTROLS = new Set(["INPUT", "SELECT", "TEXTAREA"]);

/** An element's text as assistive technology reads it: without its aria-hidden parts (a required
 * field's label hides its asterisk so) and without a field it wraps. */
function spokenText(el: Element): string {
  let text = "";
  for (const child of el.childNodes) {
    if (child.nodeType === Node.TEXT_NODE) text += child.textContent ?? "";
    else if (
      child instanceof Element &&
      child.getAttribute("aria-hidden") !== "true" &&
      !CONTROLS.has(child.tagName)
    ) {
      text += spokenText(child);
    }
  }
  return text;
}

export function accessibleName(el: Element): string {
  const label = el.getAttribute("aria-label");
  if (label) return label;
  const by = el.getAttribute("aria-labelledby");
  if (by) {
    return by
      .split(/\s+/)
      .map((id) => {
        const named = document.getElementById(id);
        return named ? spokenText(named) : "";
      })
      .join(" ");
  }
  if (el.id) {
    const forLabel = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
    if (forLabel) return spokenText(forLabel);
  }
  const wrapping = el.closest("label");
  if (wrapping) return spokenText(wrapping);
  const tag = el.tagName.toLowerCase();
  if (tag !== "input" && tag !== "textarea" && tag !== "select") {
    const text = spokenText(el);
    if (text.trim()) return text;
  }
  return el.getAttribute("title") ?? el.getAttribute("placeholder") ?? "";
}

type Found = { el: HTMLElement } | { refusal: string };

function find(target: UiTarget): Found {
  if ("testId" in target) {
    let scope: ParentNode = document;
    if (target.within !== undefined) {
      const outer = find({ testId: target.within });
      if ("refusal" in outer) return outer;
      scope = outer.el;
    }
    const all = [
      ...scope.querySelectorAll<HTMLElement>(`[data-testid="${CSS.escape(target.testId)}"]`),
    ].filter((el) => !hidden(el));
    if (all.length === 1) return { el: all[0] };
    return all.length === 0
      ? { refusal: `The screen has no ${targetNoun(target)}.` }
      : {
          refusal:
            `The screen has ${all.length} of the ${targetNoun(target)}; name the one by ` +
            `"within", the test id of the element it is in.`,
        };
  }
  const selector = ROLE_SELECTORS[target.role];
  if (selector === undefined) {
    return {
      refusal:
        `"${target.role}" is not a role this can name; ` +
        `use one of ${Object.keys(ROLE_SELECTORS).join(", ")}, or a test id.`,
    };
  }
  const wanted = normalized(target.name);
  const all = [...document.querySelectorAll<HTMLElement>(selector)].filter(
    (el) => !hidden(el) && normalized(accessibleName(el)) === wanted,
  );
  if (all.length === 1) return { el: all[0] };
  return all.length === 0
    ? { refusal: `The screen has no ${targetNoun(target)}.` }
    : { refusal: `The screen has ${all.length} of the ${targetNoun(target)}; name it by test id.` };
}

/** The target once the screen has it, or why it does not within the wait. */
async function located(
  target: UiTarget,
  waitMs: number,
  signal: AbortSignal | undefined,
): Promise<Found> {
  const deadline = Date.now() + waitMs;
  for (;;) {
    const found = find(target);
    // Steps abandoned while one waits (a tour step that stopped on its page's refusal) wait no
    // longer for an element that will not come.
    if ("el" in found || Date.now() >= deadline || signal?.aborted) return found;
    await sleep(100);
  }
}

async function highlighted(el: HTMLElement, paceMs: number): Promise<void> {
  el.scrollIntoView?.({ block: "center", behavior: paceMs > 0 ? "smooth" : "auto" });
  el.classList.add(HIGHLIGHT);
  await sleep(paceMs);
}

function release(el: HTMLElement) {
  el.classList.remove(HIGHLIGHT);
}

/** The most options a refusal or the screen names; the rest are counted. Matches the most any
 * dropdown shows at once (components/Select.tsx DROPDOWN_LIMIT), where typing narrows the rest. */
export const PICKER_OPTIONS_NAMED = 100;

/** A picker's options as a refusal names them: quoted, in order, the rest counted. */
function offeredText(labels: string[]): string {
  const named = labels.slice(0, PICKER_OPTIONS_NAMED).map((l) => `"${l}"`);
  const more = labels.length - named.length;
  return more > 0 ? `${named.join(", ")} and ${more} more` : named.join(", ");
}

/** Whether `el` is a picker: a select, or an input whose options open in a list. */
export function isPicker(el: HTMLElement): boolean {
  return (
    el instanceof HTMLSelectElement ||
    el.getAttribute("role") === "combobox" ||
    el.getAttribute("aria-haspopup") === "listbox"
  );
}

const PICKER_SELECTOR =
  "select, [role='combobox'], input[aria-haspopup='listbox'], button[aria-haspopup='listbox']";

/** The picker a step names: the element itself, or the one picker inside it (a form field's test
 * id is on the field around its picker). */
function pickerWithin(el: HTMLElement): HTMLElement | null {
  if (isPicker(el)) return el;
  const inner = [...el.querySelectorAll<HTMLElement>(PICKER_SELECTOR)].filter((p) => !hidden(p));
  return inner.length === 1 ? inner[0] : null;
}

/** Why a picker takes no typed value: it is chosen from, and these are what it offers. */
function pickerRefusal(el: HTMLElement): string {
  const picker = pickerOf(el);
  const offered = picker ? picker.options.filter((o) => !o.disabled).map((o) => o.label) : [];
  const several = picker?.multiple ? "one or more of " : "";
  return offered.length
    ? `it is a picker, not a text field: choose ${several}the options it offers, ${offeredText(offered)}`
    : "it is a picker, not a text field: choose one of the options it lists";
}

/** Types `value` into a field as a person's typing would arrive: React reads the input event. */
function typeInto(el: HTMLElement, value: string): string | null {
  if (isPicker(el)) return pickerRefusal(el);
  // A code field takes its text by a CodeMirror transaction, so its onChange fires (REQ-2115).
  const code = codeFieldOf(el);
  if (code !== null) {
    if (readCodeField(code).readOnly) {
      return `"${accessibleName(code).trim()}" is a read-only code editor`;
    }
    replaceCodeFieldText(code, value);
    return null;
  }
  if (!(el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement)) {
    return "it is not a text field";
  }
  const proto = el instanceof HTMLInputElement ? HTMLInputElement : HTMLTextAreaElement;
  Object.getOwnPropertyDescriptor(proto.prototype, "value")?.set?.call(el, value);
  el.dispatchEvent(new Event("input", { bubbles: true }));
  el.dispatchEvent(new Event("change", { bubbles: true }));
  return null;
}

/** A press as the page's own handlers take one: the element's click. */
function click(el: HTMLElement) {
  el.focus();
  el.click();
}

/** What a choice comes to: why it could not be made, or the labels the picker now holds (null
 * for a hand-built list that publishes no selection). */
type Chosen = { why: string } | { holds: string[] | null };

/** Picks each of `wanted` in a select or a combobox, from the options it offers, by label. */
async function chooseIn(
  el: HTMLElement,
  option: string | string[],
  ctx: UiActionContext,
): Promise<Chosen> {
  const wanted = Array.isArray(option) ? option : [option];
  const picker = pickerOf(el);
  if (wanted.length > 1 && picker !== null && !picker.multiple) {
    return { why: `it holds one option; choose one of ${wanted.map((w) => `"${w}"`).join(", ")}` };
  }
  if (el instanceof HTMLSelectElement) return chooseInSelect(el, wanted);
  for (const label of wanted) {
    const why =
      picker === null
        ? await pickInList(el, label, ctx)
        : await pickPublished(el, picker, label, ctx);
    if (why) return { why };
  }
  // Close the list the choices opened, as Escape closes it for a person. Only a list still open:
  // with none (the options were held already, or the list closed on its pick) the Escape reaches
  // the window, and a dialog the picker is in closes on it.
  if (listOpen(el)) {
    el.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
  }
  const now = pickerOf(el);
  return { holds: now === null ? null : selectedLabels(now) };
}

/** A native select: an option is named by its text or its value, as a lookup's text leads with
 * its key mark. */
function chooseInSelect(el: HTMLSelectElement, wanted: string[]): Chosen {
  const offered = [...el.options];
  const matches: HTMLOptionElement[] = [];
  for (const label of wanted) {
    const w = normalized(label);
    const match = offered.find((o) => normalized(o.textContent) === w || normalized(o.value) === w);
    if (!match) {
      const labels = offered.map((o) => (o.textContent ?? "").trim()).filter(Boolean);
      return { why: `it offers no option "${label}"; it offers ${offeredText(labels)}` };
    }
    if (match.disabled) return { why: `its option "${label}" cannot be chosen` };
    matches.push(match);
  }
  if (el.multiple) for (const m of matches) m.selected = true;
  else el.value = matches[0].value;
  el.dispatchEvent(new Event("change", { bubbles: true }));
  return { holds: [...el.selectedOptions].map((o) => (o.textContent ?? "").trim()) };
}

/** Whether the list `el` controls is open: it names one, and the screen has it. */
function listOpen(el: HTMLElement): boolean {
  const list = el.getAttribute("aria-controls");
  return list !== null && document.getElementById(list) !== null;
}

/** Opens the list `el` controls and clicks its option labelled `label`; why not, if it cannot. */
async function clickInList(el: HTMLElement, label: string, ctx: UiActionContext) {
  const wanted = normalized(label);
  // A list already open is not pressed again: a press toggles a list that does not search closed.
  if (!listOpen(el)) click(el);
  const deadline = Date.now() + ctx.waitMs;
  for (;;) {
    // Read each time: the list it controls is named once the open dropdown has rendered.
    const listId = el.getAttribute("aria-controls");
    const list = listId ? document.getElementById(listId) : null;
    const options = list ? [...list.querySelectorAll<HTMLElement>("[role='option']")] : [];
    const match = options.find((o) => normalized(accessibleName(o)) === wanted);
    if (match) {
      await highlighted(match, ctx.paceMs);
      click(match);
      release(match);
      return { clicked: true as const };
    }
    if (Date.now() >= deadline) {
      return { offered: options.map((o) => accessibleName(o).trim()).filter(Boolean) };
    }
    await sleep(100);
  }
}

/** A hand-built list that publishes nothing: its options are read once it is open. */
async function pickInList(el: HTMLElement, label: string, ctx: UiActionContext): Promise<string> {
  const out = await clickInList(el, label, ctx);
  if ("clicked" in out) return "";
  return out.offered.length
    ? `it offers no option "${label}"; it offers ${offeredText(out.offered)}`
    : `it opened no list of options`;
}

/** A standard dropdown: its options are known before it opens, so an option it does not offer is
 * answered at once; one held already is left as it is (a second click would let it go). A
 * searchable one is narrowed to the option first, so one past the list's limit is reached. */
async function pickPublished(
  el: HTMLElement,
  picker: PickerState,
  label: string,
  ctx: UiActionContext,
): Promise<string> {
  const wanted = normalized(label);
  const match = picker.options.find((o) => normalized(o.label) === wanted);
  if (match === undefined) {
    const offered = picker.options.filter((o) => !o.disabled).map((o) => o.label);
    return `it offers no option "${label}"; it offers ${offeredText(offered)}`;
  }
  if (match.disabled) return `its option "${match.label}" cannot be chosen`;
  if (picker.selected.includes(match.value)) return "";
  if (picker.searchable) searchFor(el, match.label);
  const out = await clickInList(el, match.label, ctx);
  if (!("clicked" in out)) return `its option "${match.label}" did not appear in its list`;
  const deadline = Date.now() + ctx.waitMs;
  for (;;) {
    const now = pickerOf(el);
    if (now?.selected.includes(match.value)) return "";
    if (Date.now() >= deadline) {
      const holds = now === null ? [] : selectedLabels(now);
      return `"${match.label}" did not take; it holds ${holds.length ? offeredText(holds) : "nothing"}`;
    }
    await sleep(50);
  }
}

/** Types `text` into a searchable picker's input, as a person narrows its list. */
function searchFor(el: HTMLElement, text: string) {
  if (!(el instanceof HTMLInputElement)) return;
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set?.call(el, text);
  el.dispatchEvent(new Event("input", { bubbles: true }));
}

/** The run buttons a library draws, which take no mark of ours: GraphiQL's Execute, and the MCP
 * explorer's Send. runButtonGuard.test.ts holds each to a class its library draws. */
export const LIBRARY_RUN_BUTTONS = [".graphiql-execute-button", ".cs-button--send"] as const;

/** Controls whose change a press makes at once: a switch, a check box, a radio button, an option. */
const SET_BY_PRESS =
  'input[type="checkbox"], input[type="radio"], [role="switch"], [role="checkbox"], ' +
  '[role="radio"], [role="option"], [role="menuitemcheckbox"], [role="menuitemradio"]';

/** Whether `el` takes typed text: a text field or a code field, not one only picked from. */
function takesText(el: HTMLElement): boolean {
  if (isPicker(el)) return false;
  if (codeFieldOf(el) !== null) return true;
  if (el instanceof HTMLTextAreaElement) return !el.readOnly;
  return (
    el instanceof HTMLInputElement &&
    !el.readOnly &&
    !/^(checkbox|radio|button|submit|reset|image|file|range|color|hidden)$/.test(el.type)
  );
}

/** Whether `el` is a field that saves what it holds when it is left (REQ-2471 review 4): one that
 * takes text and says it changes something. Pressing it only places the cursor; filling it is
 * what Polly asks about, since leaving it afterwards, by any press, saves. */
function savesOnLeaving(el: HTMLElement): boolean {
  return takesText(el) && el.closest("[data-changes]")?.getAttribute("data-changes") === "true";
}

/** Holds back every focusout of `el` until the returned function is called: the question in the
 * conversation takes the focus, and a field that saves (or closes) when it is left must not do so
 * while the person is still deciding. */
function holdLeaving(el: HTMLElement): () => void {
  const held = (e: FocusEvent) => {
    if (e.target === el) e.stopPropagation();
  };
  window.addEventListener("focusout", held, true);
  window.addEventListener("blur", held, true);
  return () => {
    window.removeEventListener("focusout", held, true);
    window.removeEventListener("blur", held, true);
  };
}

/** Whether `el` sits in a form, whose own Save or action makes its changes (and asks first). */
function inForm(el: HTMLElement): boolean {
  return el.closest(".form-layout, form") !== null;
}

/** Whether pressing `el`, or choosing in it (`choosing`), changes something, so the user is asked
 * first (REQ-2471 review 3). The screen's own mark decides first: a press is declared a change only
 * for what the screen does not mark as none (a page whose presses all wait for a yes declares each,
 * and a results grid's sort is still no change there, REQ-2430). A choice, and a press on a control
 * it sets at once, may save itself: outside a form each asks unless the control says it changes
 * nothing (`data-changes="false"`); in a form only one that says it saves itself asks. */
function changes(el: HTMLElement, declared: boolean | undefined, choosing = false): boolean {
  const marked = el.closest("[data-changes]")?.getAttribute("data-changes");
  if (marked === "false") return false;
  if (declared) return true;
  // A field that saves when it is left changes nothing by being pressed: filling it asks.
  if (marked === "true") return choosing || !takesText(el);
  if (choosing || el.matches(SET_BY_PRESS)) return !inForm(el);
  if (LIBRARY_RUN_BUTTONS.some((button) => el.closest(button) !== null)) return true;
  if (el instanceof HTMLButtonElement && el.type === "submit") return true;
  return el.closest(".form-footer") !== null;
}

/** Shows `el` whole: a list that scrolls is scrolled through to its end, then back. */
async function show(el: HTMLElement, paceMs: number): Promise<void> {
  const list =
    el.scrollHeight > el.clientHeight
      ? el
      : ([...el.querySelectorAll<HTMLElement>("*")].find(
          (c) => c.scrollHeight > c.clientHeight && getComputedStyle(c).overflowY !== "visible",
        ) ?? null);
  if (list === null || paceMs === 0) {
    await sleep(paceMs * 3);
    return;
  }
  const steps = 12;
  const end = list.scrollHeight - list.clientHeight;
  for (let i = 1; i <= steps; i++) {
    list.scrollTo({ top: (end * i) / steps, behavior: "smooth" });
    await sleep(paceMs / 2);
  }
  await sleep(paceMs);
  list.scrollTo({ top: 0, behavior: "smooth" });
  await sleep(paceMs / 2);
}

function chosenText(option: string | string[]): string {
  return (Array.isArray(option) ? option : [option]).map((o) => `"${o}"`).join(", ");
}

function actionLabel(action: UiAction): string {
  const on = describeTarget(action.target);
  switch (action.do) {
    case "fill":
      return `Filled ${on} with "${action.value}".`;
    case "choose":
      return `Chose ${chosenText(action.option)} in ${on}.`;
    case "press":
      return `Pressed ${on}.`;
    case "show":
      return `Showed ${on}.`;
  }
}

// REQ-2432: how many runs are pressing controls now. A press made by a run is not the reader's own,
// so it never counts toward a Polly hint (context/pollyHints.ts).
let running = 0;

/** True while Polly's (or the tour's) steps are pressing controls on the screen. */
export function uiActionsRunning(): boolean {
  return running > 0;
}

/** Runs `actions` in order on the screen now open, stopping at the first that cannot be done. */
export async function runUiActions(
  actions: readonly UiAction[],
  ctx: UiActionContext,
): Promise<UiActionsResult> {
  running++;
  try {
    return await runSteps(actions, ctx);
  } finally {
    running--;
  }
}

async function runSteps(
  actions: readonly UiAction[],
  ctx: UiActionContext,
): Promise<UiActionsResult> {
  const steps: string[] = [];
  for (const action of actions) {
    if (ctx.signal?.aborted) {
      steps.push("Stopped: the steps were abandoned.");
      return { success: false, steps };
    }
    const found = await located(action.target, ctx.waitMs, ctx.signal);
    if ("refusal" in found) {
      steps.push(found.refusal);
      return { success: false, steps };
    }
    const el = found.el;
    await highlighted(el, ctx.paceMs);
    try {
      if (action.do === "fill") {
        const field = pickerWithin(el) ?? el;
        if (savesOnLeaving(field)) {
          const name = accessibleName(field).trim() || describeTarget(action.target);
          const asked = `Fill "${name}" with "${action.value}"? It is saved when the field is left.`;
          const resume = holdLeaving(field);
          let yes: boolean;
          try {
            yes = await ctx.confirm(asked);
          } finally {
            resume();
          }
          if (!yes) {
            steps.push(`The user declined: ${describeTarget(action.target)} was not filled.`);
            return { success: false, steps };
          }
          // Its own focus, so leaving it afterwards saves what was filled, as the user agreed.
          field.focus();
        }
        const why = typeInto(field, action.value);
        if (why) {
          steps.push(`Could not fill ${describeTarget(action.target)}: ${why}.`);
          return { success: false, steps };
        }
      } else if (action.do === "choose") {
        const picker = pickerWithin(el) ?? el;
        if (changes(picker, undefined, true)) {
          const name = accessibleName(picker).trim() || describeTarget(action.target);
          const asked = `Choose ${chosenText(action.option)} in "${name}"? It may change something.`;
          if (!(await ctx.confirm(asked))) {
            steps.push(
              `The user declined: nothing was chosen in ${describeTarget(action.target)}.`,
            );
            return { success: false, steps };
          }
        }
        const chosen = await chooseIn(picker, action.option, ctx);
        if ("why" in chosen) {
          steps.push(`Could not choose in ${describeTarget(action.target)}: ${chosen.why}.`);
          return { success: false, steps };
        }
        if (chosen.holds !== null) {
          const holds = chosen.holds.length ? offeredText(chosen.holds) : "nothing";
          steps.push(`${actionLabel(action).slice(0, -1)}; it now holds ${holds}.`);
          await sleep(ctx.paceMs);
          continue;
        }
      } else if (action.do === "press") {
        if (changes(el, action.changes)) {
          const name = accessibleName(el).trim() || describeTarget(action.target);
          if (!(await ctx.confirm(`Press "${name}"? It changes something.`))) {
            steps.push(`The user declined: ${describeTarget(action.target)} was not pressed.`);
            return { success: false, steps };
          }
        }
        click(el);
      } else {
        await show(el, ctx.paceMs);
      }
    } finally {
      release(el);
    }
    steps.push(actionLabel(action));
    await sleep(ctx.paceMs);
  }
  return { success: true, steps };
}

/** The actions Polly sent, checked: a malformed one is answered back by its position. */
export function parseUiActions(raw: unknown): UiAction[] | string {
  if (!Array.isArray(raw)) return "actions must be a list";
  const out: UiAction[] = [];
  for (const [i, a] of raw.entries()) {
    const at = `actions[${i}]`;
    if (!a || typeof a !== "object") return `${at} is not an object`;
    const { do: kind, target } = a as Record<string, unknown>;
    if (!target || typeof target !== "object") return `${at}.target is required`;
    const t = target as Record<string, unknown>;
    const parsedTarget: UiTarget | null =
      typeof t.testId === "string"
        ? typeof t.within === "string"
          ? { testId: t.testId, within: t.within }
          : { testId: t.testId }
        : typeof t.role === "string" && typeof t.name === "string"
          ? { role: t.role, name: t.name }
          : null;
    if (parsedTarget === null) return `${at}.target names neither a testId nor a role and name`;
    const rest = a as Record<string, unknown>;
    if (kind === "fill" && typeof rest.value === "string") {
      out.push({ do: "fill", target: parsedTarget, value: rest.value });
    } else if (kind === "choose" && typeof rest.option === "string") {
      out.push({ do: "choose", target: parsedTarget, option: rest.option });
    } else if (
      kind === "choose" &&
      Array.isArray(rest.option) &&
      rest.option.length > 0 &&
      rest.option.every((o) => typeof o === "string")
    ) {
      out.push({ do: "choose", target: parsedTarget, option: rest.option as string[] });
    } else if (kind === "press") {
      out.push({ do: "press", target: parsedTarget, changes: rest.changes === true });
    } else if (kind === "show") {
      out.push({ do: "show", target: parsedTarget });
    } else {
      return (
        `${at}: "do" must be fill (with value), choose (with option, or a list of options), ` +
        `press or show`
      );
    }
  }
  return out;
}
