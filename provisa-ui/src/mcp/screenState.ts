// Copyright (c) 2026 Kenneth Stott
// Canary: e7a01fb0-3b2f-4edf-8e73-b15f9aa93814
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useEffect, useMemo, useSyncExternalStore } from "react";
import { currentDataAddress } from "../lib/dataAddress";
import { CODE_FIELD_SELECTOR, readCodeField, type CodeFieldState } from "./codeFields";
import { pickerOf, selectedLabels } from "./pickers";
import { accessibleName, hidden, isPicker, PICKER_OPTIONS_NAMED } from "./uiActions";

/**
 * REQ-2115: what Polly's read_screen tool reports — the screen the user is looking at, read from
 * their own session. Each query editor publishes its text from its own state (never scraped from
 * the DOM), keyed by the route that shows it: the Python tab stays mounted while hidden, so only
 * the editor of the route on screen is reported. Each mounted result grid publishes its columns
 * and row count, never its rows: each column's type, whether the rows are partial or a sample, and
 * the sort and grouping in force (REQ-2430). A page with no query editor publishes its main
 * inputs instead: the method and body of a gRPC call, the URL and field selection of a JSON:API
 * read, the operation, parameters and body of an OpenAPI call.
 */
export type EditorLanguage = "sql" | "graphql" | "cypher" | "sparql" | "python";

export interface ScreenEditor {
  language: EditorLanguage;
  text: string;
  /** The open query tab's title; null on a surface with no tabs. */
  tab: string | null;
}

/** REQ-2430: the rows held are the run's sample (the SQL page's Sample control): its mode and the
 * row count it took. */
export interface ScreenSample {
  mode: "first" | "last" | "random";
  rows: number;
}

export interface ScreenGrid {
  columns: string[];
  /** REQ-2430: each column's type, in the order of `columns`, as its filter reads it. */
  types: string[];
  rows: number;
  /** The rows held are part of a longer answer (cut at a row limit). */
  partial: boolean;
  /** REQ-2430: the rows held are a sample of the result; null when they are not. */
  sample: ScreenSample | null;
  /** REQ-2430: the sort in force, first key first, and the columns grouped by, outermost first. */
  sort: { column: string; dir: "asc" | "desc" }[];
  groupBy: string[];
}

/** How a tag got onto an object: put there (assigned), from the glossary term a column means
 * (inherited), or read off the object's own registration (derived). */
export type TagVia = "assigned" | "inherited" | "derived";

/** One tag an object on screen carries, as its chip shows it. */
export interface ScreenTag {
  /** The tag's id, with its parameter when the assignment carries one ("entity:customer"). */
  id: string;
  via: TagVia;
  /** The tag requires a citation and this assignment cites nothing. */
  citationGap: boolean;
  /** A place the assignment cites changed or is gone. */
  needsReview: boolean;
  /** The assignment's expiry date has passed. */
  expired: boolean;
}

/** An object on screen with tag chips: its kind and key (as the tags report keys it, kind:id),
 * the test id of its tag control (to name its chips and picker within it), and its tags. */
export interface ScreenTaggedObject {
  kind: string;
  key: string;
  control: string;
  /** No picker: the tags are read here, not edited. */
  readOnly: boolean;
  tags: ScreenTag[];
}

/** A page's main inputs, named as the page names them; JSON values only. */
export type ScreenInputs = Record<string, unknown>;

const editors = new Map<string, ScreenEditor>();
const grids = new Map<symbol, ScreenGrid>();
const tagged = new Map<symbol, ScreenTaggedObject>();
/** How to read each page's inputs: read at the moment the screen is read, since the OpenAPI page's
 * inputs live in its docs frame and change without the page rendering. A page may publish from
 * more than one place (Tables and its ERD), so a route's readers are merged. */
const inputReaders = new Map<symbol, { route: string; read: () => ScreenInputs }>();

function readersOf(route: string) {
  return [...inputReaders.values()].filter((reader) => reader.route === route);
}
/** REQ-2435: told whenever an editor or a result grid is published or withdrawn, so what is read
 * from them at a glance (useScreenGlance) follows the screen. */
const watchers = new Set<() => void>();
/** Bumped on each publish or withdrawal: the snapshot useSyncExternalStore compares. */
let published = 0;

function changed(): void {
  published += 1;
  for (const tell of watchers) tell();
}

function watch(tell: () => void): () => void {
  watchers.add(tell);
  return () => {
    watchers.delete(tell);
  };
}

/** Waiting for a page's editor or inputs to publish, by route. */
const awaited = new Map<string, Set<() => void>>();

/** The routes whose page shows a query editor; each publishes it with useScreenEditor. A route
 * here whose editor has not published yet is still loading (the Python tab is loaded on first
 * open), never a page without one. */
export const EDITOR_ROUTES: ReadonlySet<string> = new Set([
  "/sql",
  "/query",
  "/graph",
  "/sparql",
  "/python",
]);

/** The routes whose page publishes its inputs with useScreenInputs or useScreenInputsReader; as
 * with EDITOR_ROUTES, one that has not published yet is still loading. */
export const INPUT_ROUTES: ReadonlySet<string> = new Set([
  "/grpc",
  "/jsonapi",
  "/odata",
  "/openapi",
  "/tables",
  "/relationships",
  "/data-products",
  "/context/ontology",
  "/context/entities",
  "/explore",
]);

function wakeWaiters(route: string): void {
  for (const wake of awaited.get(route) ?? []) wake();
  awaited.delete(route);
}

/** Publish the editor `route` shows, while the calling component is mounted. */
export function useScreenEditor(route: string, editor: ScreenEditor): void {
  const { language, text, tab } = editor;
  useEffect(() => {
    editors.set(route, { language, text, tab });
    wakeWaiters(route);
    changed();
    return () => {
      editors.delete(route);
      changed();
    };
  }, [route, language, text, tab]);
}

/** Publish how to read the inputs `route` shows, while the calling component is mounted. */
export function useScreenInputsReader(route: string, read: () => ScreenInputs): void {
  useEffect(() => {
    const id = Symbol("inputs");
    inputReaders.set(id, { route, read });
    wakeWaiters(route);
    return () => {
      inputReaders.delete(id);
    };
  }, [route, read]);
}

/** Publish the inputs `route` shows, while the calling component is mounted. */
export function useScreenInputs(route: string, inputs: ScreenInputs): void {
  // By value: a page builds this object on every render, and only a change is a new publish.
  const text = JSON.stringify(inputs);
  const read = useMemo(() => () => JSON.parse(text) as ScreenInputs, [text]);
  useScreenInputsReader(route, read);
}

/** Publish a result grid on screen, while the calling component is mounted. */
export function useScreenGrid(grid: ScreenGrid): void {
  // By value: the grid builds this object on every render, and only a change is a new publish.
  const text = JSON.stringify(grid);
  useEffect(() => {
    const id = Symbol("grid");
    grids.set(id, JSON.parse(text) as ScreenGrid);
    changed();
    return () => {
      grids.delete(id);
      changed();
    };
  }, [text]);
}

/** Publish an object's tags while the calling tag control is mounted; null publishes nothing (an
 * object not yet saved has no key). Read with the screen, only while its control is on screen. */
export function useScreenTags(object: ScreenTaggedObject | null): void {
  // By value: the control builds this object on every render, and only a change is a new publish.
  const text = object === null ? null : JSON.stringify(object);
  useEffect(() => {
    if (text === null) return;
    const id = Symbol("tags");
    tagged.set(id, JSON.parse(text) as ScreenTaggedObject);
    return () => {
      tagged.delete(id);
    };
  }, [text]);
}

// A form's code field (CodeEditorField) is a field, read from its editor (codeFields.ts).
const FIELD_SELECTOR = `input, textarea, select, ${CODE_FIELD_SELECTOR}`;
// Polly's own chat and the query editors are not form fields: the query editors are reported from
// their own state above.
const CHAT = "[data-testid='chat-panel']";
// REQ-2430: a list labelled with a result's own values (a column filter's checklist) is never read:
// read_screen reports a grid's columns, never its rows.
export const ROW_VALUES_ATTR = "data-row-values";
const NOT_FIELDS = `${CHAT}, .cm-editor, .graphiql-container, .monaco-editor, [${ROW_VALUES_ATTR}]`;

const BUTTON_PICKER_SELECTOR = "button[aria-haspopup='listbox'], button[role='combobox']";

function onScreen(el: HTMLElement): boolean {
  return !hidden(el) && el.checkVisibility();
}

/** A labelled field; a code field also says its language and whether it is read-only. */
type ScreenField =
  { label: string; value: string | boolean } | ({ label: string } & CodeFieldState);

function fieldValue(el: HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement) {
  if (el instanceof HTMLInputElement && (el.type === "checkbox" || el.type === "radio")) {
    return el.checked;
  }
  // A password field shows one dot per character, and so does this.
  if (el instanceof HTMLInputElement && el.type === "password") return "•".repeat(el.value.length);
  return el.value;
}

function screenTags(): ScreenTaggedObject[] {
  const seen = new Set<string>();
  return [...tagged.values()].filter((object) => {
    const el = document.querySelector<HTMLElement>(`[data-testid="${CSS.escape(object.control)}"]`);
    if (el === null || !onScreen(el) || seen.has(object.key)) return false;
    seen.add(object.key);
    return true;
  });
}

/** A select or dropdown on screen, by its label: the options it offers (the first
 * PICKER_OPTIONS_NAMED, the rest counted), those of them that cannot be chosen, and what it holds. */
export interface ScreenPicker {
  label: string;
  multiple: boolean;
  options: string[];
  /** How many options it offers past those listed; typing into it narrows them. */
  moreOptions: number;
  disabled: string[];
  selected: string[];
}

/** The labelled fields and pickers on screen. A picker whose options are known (a native select,
 * a standard dropdown) is a picker, never a field: its input holds only what is typed to search. */
function screenControls(): { fields: ScreenField[]; pickers: ScreenPicker[] } {
  const fields: ScreenField[] = [];
  const pickers: ScreenPicker[] = [];
  // A picker drawn as a button (a summary of what it holds) is no field, but is a picker.
  const buttonPickers = [
    ...document.querySelectorAll<HTMLInputElement>(BUTTON_PICKER_SELECTOR),
  ].filter((el) => pickerOf(el) !== null);
  for (const el of [
    ...document.querySelectorAll<HTMLInputElement>(FIELD_SELECTOR),
    ...buttonPickers,
  ]) {
    const code = el.matches(CODE_FIELD_SELECTOR);
    if (code ? el.closest(CHAT) : el.type === "hidden" || el.closest(NOT_FIELDS)) continue;
    if (!onScreen(el)) continue;
    const label = accessibleName(el).trim();
    if (!label) continue;
    const picker = !code && isPicker(el) ? pickerOf(el) : null;
    if (picker !== null) {
      const labels = picker.options.map((o) => o.label);
      pickers.push({
        label,
        multiple: picker.multiple,
        options: labels.slice(0, PICKER_OPTIONS_NAMED),
        moreOptions: Math.max(0, labels.length - PICKER_OPTIONS_NAMED),
        disabled: picker.options.filter((o) => o.disabled).map((o) => o.label),
        selected: selectedLabels(picker),
      });
    } else {
      fields.push(code ? { label, ...readCodeField(el) } : { label, value: fieldValue(el) });
    }
  }
  return { fields, pickers };
}

/** The editor and result grids of the screen at `route`, read without waiting: what read_screen
 * reports of them, the one read both use. */
export function screenGlance(route: string): Pick<Screen, "editor" | "results"> {
  return { editor: editors.get(route) ?? null, results: [...grids.values()] };
}

/** REQ-2435: screenGlance(route), read again whenever an editor or a grid publishes or withdraws. */
export function useScreenGlance(route: string): Pick<Screen, "editor" | "results"> {
  // Subscribed only to render again on a change; the read itself is cheap.
  useSyncExternalStore(watch, () => published);
  return screenGlance(route);
}

export interface Screen {
  route: string;
  /** The data node a coordinator-served UI sends its data calls to (REQ-1916), as the NavBar's
   * data address control reads it; null when the UI is not coordinator-served. */
  dataNode: string | null;
  /** The editor of the route on screen; null on a route with none. */
  editor: ScreenEditor | null;
  /** The main inputs of the route on screen; null on a route that publishes none. */
  inputs: ScreenInputs | null;
  fields: ScreenField[];
  /** Each labelled select or dropdown on screen, with its options and what it holds. */
  pickers: ScreenPicker[];
  results: ScreenGrid[];
  /** Each object on screen with tag chips, and its tags. */
  tags: ScreenTaggedObject[];
}

/** Resolves true once `route`'s editor or inputs have published, false after `waitMs`. */
function pagePublished(route: string, waitMs: number): Promise<boolean> {
  if (editors.has(route) || readersOf(route).length > 0) return Promise.resolve(true);
  return new Promise((resolve) => {
    const wakers = awaited.get(route) ?? new Set<() => void>();
    awaited.set(route, wakers);
    const wake = () => {
      clearTimeout(timer);
      resolve(true);
    };
    const timer = setTimeout(() => {
      wakers.delete(wake);
      resolve(false);
    }, waitMs);
    wakers.add(wake);
  });
}

/** The screen as read_screen reports it. On a route that shows an editor or publishes inputs,
 * waits up to `waitMs` for them; a string when they have not, naming the route, rather than a
 * screen read as having neither. */
export async function readScreen(waitMs: number): Promise<Screen | string> {
  const { pathname } = window.location;
  if (EDITOR_ROUTES.has(pathname) && !(await pagePublished(pathname, waitMs))) {
    return `the editor on ${pathname} has not loaded within ${waitMs / 1000}s`;
  }
  if (INPUT_ROUTES.has(pathname) && !(await pagePublished(pathname, waitMs))) {
    return `the page on ${pathname} has not loaded within ${waitMs / 1000}s`;
  }
  const readers = readersOf(pathname);
  let dataNode: string | null;
  try {
    dataNode = await currentDataAddress();
  } catch (err) {
    return `the data node could not be read: ${err instanceof Error ? err.message : String(err)}`;
  }
  const { editor, results } = screenGlance(pathname);
  return {
    route: `${window.location.pathname}${window.location.search}`,
    dataNode,
    editor,
    inputs: readers.length > 0 ? Object.assign({}, ...readers.map(({ read }) => read())) : null,
    ...screenControls(),
    results,
    tags: screenTags(),
  };
}
