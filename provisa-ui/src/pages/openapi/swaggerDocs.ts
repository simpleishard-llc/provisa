// Copyright (c) 2026 Kenneth Stott
// Canary: 91e3a7d0-6b24-4c8f-a5d7-08f2c4be1d63
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

/** The OpenAPI page's docs are a Swagger UI in a frame: nothing outside it holds what is typed
 * there, so what the page hands it and what it reads back both go through the frame's own DOM. */

type ParamInput = HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement;

const PARAM_INPUT = "input, select, textarea";
const ADD_ITEM = ".json-schema-form-item-add";
const REMOVE_ITEM = ".json-schema-form-item-remove";
// One item's field in an "Add item" list editor: a textarea for a JSON object item, an input for a
// string item. The row holds nothing else to type in.
const ITEM_FIELD = "textarea, input";
const BODY_INPUT = ".opblock-section-request-body textarea, textarea.body-param__text";

/** A call as the page is handed it: `METHOD /path?query`. Null when it is not one. */
export function parseCall(openApiUrl: string) {
  const call = openApiUrl.trim().match(/^(\S+)\s+([^?\s]+)(?:\?(.*))?$/);
  if (!call) return null;
  const [, method, path, query = ""] = call;
  return { method: method.toLowerCase(), path, params: new URLSearchParams(query) };
}

function operationPath(block: Element): string {
  return block.querySelector("[data-path]")?.getAttribute("data-path") ?? "";
}

function operationMethod(block: Element): string {
  return block.querySelector(".opblock-summary-method")?.textContent?.trim().toLowerCase() ?? "";
}

/** The operation block of `method fullPath`. data-path is relative to the server base (e.g.
 * /pet-store/inquiries), but NL gives the full path (/data/rest/pet-store/inquiries). */
export function findOperation(doc: Document, method: string, fullPath: string) {
  return Array.from(doc.querySelectorAll<HTMLElement>(".opblock")).find(
    (b) => operationMethod(b) === method && fullPath.endsWith(operationPath(b)),
  );
}

type WaitFor = (predicate: () => boolean) => Promise<boolean>;

/** The operation block of `method fullPath`, its tag opened to render it. The docs start with every
 * tag collapsed (openapi_spec.py: docExpansion "none"), and a collapsed tag renders none of its
 * operations. Each closed tag is opened in turn, the one the path names first (a table's tag is its
 * domain, the path's first segment under the server base), and closed again when it does not hold
 * the operation. Undefined when no tag does. */
export async function revealOperation(
  doc: Document,
  method: string,
  fullPath: string,
  waitFor: WaitFor,
): Promise<HTMLElement | undefined> {
  const shown = findOperation(doc, method, fullPath);
  if (shown) return shown;
  const segments = fullPath.split("/");
  const headers = Array.from(doc.querySelectorAll<HTMLElement>(".opblock-tag[data-tag]")).filter(
    (h) => h.getAttribute("data-is-open") !== "true",
  );
  const named = (h: HTMLElement) => segments.includes(h.getAttribute("data-tag") ?? "");
  for (const header of [...headers.filter(named), ...headers.filter((h) => !named(h))]) {
    header.click();
    await waitFor(() => header.getAttribute("data-is-open") === "true");
    await waitFor(() => !!findOperation(doc, method, fullPath));
    const block = findOperation(doc, method, fullPath);
    if (block) return block;
    header.click();
  }
  return undefined;
}

function paramRow(block: Element, name: string): Element | null {
  return block.querySelector(`tr[data-param-name="${CSS.escape(name)}"]`);
}

/** Whether the operation takes this query parameter. */
export function hasParam(block: Element, name: string): boolean {
  return paramRow(block, name) !== null;
}

/** A list parameter's items as the URL spells them, each as its field takes it. Two spellings, both
 * the OpenAPI document's: a JSON-content parameter (`filter`, `orderBy`) is a JSON array of
 * objects, each item typed as its JSON; a form-style array (`fields`, style form, explode false) is
 * comma-separated, each item typed as written (REQ-1929: `fields=id,breed.name`). */
function listItems(value: string): string[] {
  if (value.trimStart().startsWith("[")) {
    return (JSON.parse(value) as unknown[]).map((item) => JSON.stringify(item));
  }
  return value.split(",");
}

/** A list parameter renders as an "Add item" editor, one field per item, and no field for the
 * list. The list is typed in item by item, as the user would.
 *
 * Every item is added before any is typed. Swagger UI's list editor builds an added item from the
 * list as last rendered, and an item's field reports its value to the list only after a 350 ms
 * debounce: an item added while a typed value was still on its way replaced the list without that
 * value, so only the last item typed kept its own and the rest kept the added item's example
 * (run 46425702185: `id,breedName,...,employee.lastName` sent as `breedName` nine times, then
 * `employee.lastName`). With the list's length settled first, each field's report sets its own
 * item. */
async function typeItems(row: Element, items: string[], waitFor: WaitFor): Promise<void> {
  const add = () => row.querySelector<HTMLElement>(ADD_ITEM);
  const fields = () => row.querySelectorAll<HTMLTextAreaElement | HTMLInputElement>(ITEM_FIELD);
  for (const remove of row.querySelectorAll<HTMLElement>(REMOVE_ITEM)) remove.click();
  await waitFor(() => fields().length === 0);
  for (let i = 0; i < items.length; i++) {
    add()?.click();
    await waitFor(() => fields().length > i);
  }
  const added = fields();
  for (const [i, item] of items.entries()) typeInto(added[i], item);
}

/** Sets a parameter as the user would. */
export async function setParam(
  block: Element,
  name: string,
  value: string,
  waitFor: WaitFor,
): Promise<void> {
  const row = paramRow(block, name);
  if (row?.querySelector(ADD_ITEM)) {
    await typeItems(row, listItems(value), waitFor);
    return;
  }
  const input = row?.querySelector<ParamInput>(PARAM_INPUT);
  if (input) typeInto(input, value);
}

/** Empties every parameter the hand-off does not name: Swagger UI fills a JSON list parameter
 * (`filter`) with an example item, and sent, that example narrows the call to rows it matches. */
export async function clearOtherParams(
  block: Element,
  handed: Set<string>,
  waitFor: WaitFor,
): Promise<void> {
  for (const row of block.querySelectorAll("tr[data-param-name]")) {
    if (handed.has(row.getAttribute("data-param-name") ?? "")) continue;
    if (row.querySelector(ADD_ITEM)) {
      await typeItems(row, [], waitFor);
      continue;
    }
    const input = row.querySelector<ParamInput>(PARAM_INPUT);
    if (input && inputValue(input) !== "") typeInto(input, "");
  }
}

/** The Swagger UI the docs page made (openapi_spec.py: window.ui): its store, from which it builds
 * the call Execute sends. */
interface DocsSystem {
  specSelectors: {
    /** Each parameter's value, by `<in>.<name>`. */
    parameterValues(pathMethod: [string, string]): { toJS(): Record<string, unknown> };
  };
  oas3Selectors: { requestBodyValue(path: string, method: string): unknown };
}

function docsSystem(block: Element): DocsSystem {
  return (block.ownerDocument.defaultView as unknown as { ui: DocsSystem }).ui;
}

/** Whether the store's value of a parameter is the one the call names; "" is none. */
function holds(held: unknown, named: string): boolean {
  if (held === undefined || held === null || held === "") return named === "";
  if (!Array.isArray(held)) return String(held) === named;
  const items = held.map((item) => (typeof item === "string" ? item : JSON.stringify(item)));
  // Sorted: a multi-select (`fields`) holds its choices in the order it offers them.
  const wanted = named === "" ? [] : listItems(named);
  return JSON.stringify(items.sort()) === JSON.stringify(wanted.sort());
}

/** The parameters the docs do not hold as the call names them: one it names with another value, or
 * one it does not name with any. A field reports its value to the store some time after it is
 * typed (350 ms after typing pauses, then a render), and Execute sends what the store holds. */
export function paramsNotHeld(block: Element, handed: URLSearchParams): string[] {
  const values = docsSystem(block)
    .specSelectors.parameterValues([operationPath(block), operationMethod(block)])
    .toJS();
  // Every parameter of the REST document is in the query (openapi_spec.py).
  return Array.from(
    block.querySelectorAll("tr[data-param-name]"),
    (row) => row.getAttribute("data-param-name") ?? "",
  ).filter((name) => !holds(values[`query.${name}`], handed.get(name) ?? ""));
}

/** Whether the docs hold this request body. */
export function bodyHeld(block: Element, text: string): boolean {
  const { requestBodyValue } = docsSystem(block).oas3Selectors;
  return requestBodyValue(operationPath(block), operationMethod(block)) === text;
}

export function bodyInput(block: Element): HTMLTextAreaElement | null {
  return block.querySelector<HTMLTextAreaElement>(BODY_INPUT);
}

/** Sets a field as typing would: the value setter of the element's own kind, from the docs frame's
 * own window (a table's parameters are one JSON object, typed in a textarea, which the input
 * setter refuses: "Illegal invocation"), then the events Swagger UI's React tree listens for. */
export function typeInto(input: ParamInput, value: string): void {
  const view = (input.ownerDocument.defaultView ?? window) as typeof window;
  if (input instanceof view.HTMLSelectElement && input.multiple) {
    // A list parameter of enum values (`fields`) is a multi-select: comma-separated in the URL.
    const chosen = new Set(value.split(","));
    for (const option of input.options) option.selected = chosen.has(option.value);
  } else {
    const proto =
      input.tagName === "SELECT"
        ? view.HTMLSelectElement.prototype
        : input.tagName === "TEXTAREA"
          ? view.HTMLTextAreaElement.prototype
          : view.HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, "value")?.set?.call(input, value);
  }
  input.dispatchEvent(new Event("input", { bubbles: true }));
  input.dispatchEvent(new Event("change", { bubbles: true }));
}

function inputValue(input: ParamInput): string {
  const view = (input.ownerDocument.defaultView ?? window) as typeof window;
  if (input instanceof view.HTMLSelectElement && input.multiple) {
    return Array.from(input.selectedOptions, (o) => o.value).join(",");
  }
  return input.value;
}

/** A list of items as the URL spells it, or a field's value. */
function rowValue(row: Element): string {
  if (row.querySelector(ADD_ITEM)) {
    const fields = Array.from(
      row.querySelectorAll<HTMLTextAreaElement | HTMLInputElement>(ITEM_FIELD),
    );
    if (fields.length === 0) return "";
    const items = fields.map((f) => f.value);
    // String items (a form-style list) are comma-separated; object items are a JSON array.
    return fields[0].tagName === "INPUT" ? items.join(",") : `[${items.join(",")}]`;
  }
  const input = row.querySelector<ParamInput>(PARAM_INPUT);
  return input ? inputValue(input) : "";
}

/** What Swagger UI sent: the URL it shows for the last call. */
function requestUrl(block: Element): string | null {
  return block.querySelector(".request-url pre")?.textContent?.trim() || null;
}

export interface ShownOperation {
  operation: string;
  parameters: Record<string, string>;
  body: string | null;
  requestUrl: string | null;
}

/** The operation open in the docs, the last opened when there are several; null when none is. */
export function shownOperation(doc: Document | null | undefined): ShownOperation | null {
  const open = Array.from(doc?.querySelectorAll(".opblock.is-open") ?? []);
  const block = open[open.length - 1];
  if (!block) return null;
  const parameters: Record<string, string> = {};
  for (const row of block.querySelectorAll("tr[data-param-name]")) {
    const name = row.getAttribute("data-param-name") ?? "";
    const value = rowValue(row);
    if (value) parameters[name] = value;
  }
  return {
    operation: `${operationMethod(block).toUpperCase()} ${operationPath(block)}`,
    parameters,
    body: bodyInput(block)?.value ?? null,
    requestUrl: requestUrl(block),
  };
}
