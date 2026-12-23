// Copyright (c) 2026 Kenneth Stott
// Canary: 294f13d4-021b-4aef-9594-916e7a65b074
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 (amended 2026-12-19, PANEL HEAD OVERFLOW): a detail panel's action bar never wraps. The
// actions that fit stay beside the title; the rest go into a (...) More actions menu at the bar's
// end, the page header's overflow (OverflowRow). The guard fails a head that can wrap: a stylesheet
// that lets the head or its actions wrap, or a PanelActions that does not draw its actions through
// the shared overflow.

import { readFileSync, readdirSync, statSync } from "node:fs";
import { join, relative } from "node:path";
import { useState, type ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ActionIcon, Button, Group, Popover } from "@mantine/core";
import { act, fireEvent, render, screen, waitFor, within } from "../../../test-utils/render";
import { Tip } from "../../Tip";
import { PanelDelete } from "../PanelDelete";
import { PanelToggle } from "../PanelToggle";
import { PanelActions, SplitPane } from "../SplitPane";

const SRC = join(__dirname, "..", "..", "..");

function stylesheets(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) return name === "node_modules" ? [] : stylesheets(path);
    return name.endsWith(".css") ? [path] : [];
  });
}

/** Each rule of `css` whose selector names the head or its actions and that lets them wrap. */
export function wrappingHeadRules(css: string): string[] {
  const found: string[] = [];
  for (const rule of css.replace(/\/\*[\s\S]*?\*\//g, "").matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    const selector = rule[1].trim();
    if (!/split-pane__(head|actions)|panel-head-actions/.test(selector)) continue;
    if (/flex-wrap\s*:\s*wrap\b|flex-flow\s*:[^;]*\bwrap\b(?!-)/.test(rule[2]))
      found.push(selector);
  }
  return found;
}

describe("the rule itself", () => {
  it("fails a head or actions rule that wraps, and leaves one that does not", () => {
    expect(wrappingHeadRules(".split-pane__head { display: flex; flex-wrap: wrap; }")).toEqual([
      ".split-pane__head",
    ]);
    expect(wrappingHeadRules(".split-pane__actions { flex-flow: row wrap; }")).toEqual([
      ".split-pane__actions",
    ]);
    expect(wrappingHeadRules(".split-pane__head { flex-wrap: nowrap; }")).toEqual([]);
    expect(wrappingHeadRules(".other { flex-wrap: wrap; }")).toEqual([]);
  });
});

describe("no stylesheet lets a panel head wrap", () => {
  const sheets = stylesheets(SRC);

  it("reads the stylesheet that lays the head out", () => {
    const head = sheets.filter((s) => /\.split-pane__head\s*\{/.test(readFileSync(s, "utf8")));
    expect(head.length).toBeGreaterThan(0);
    for (const s of head) expect(readFileSync(s, "utf8")).toMatch(/flex-wrap:\s*nowrap/);
  });

  for (const sheet of sheets) {
    it(relative(SRC, sheet), () => {
      expect(wrappingHeadRules(readFileSync(sheet, "utf8"))).toEqual([]);
    });
  }
});

describe("PanelActions draws its actions through the shared overflow", () => {
  it("renders OverflowRow and no overflow of its own", () => {
    const text = readFileSync(join(SRC, "components", "list", "SplitPane.tsx"), "utf8");
    expect(text).toMatch(/import \{ OverflowRow[^}]*\} from "\.\.\/OverflowRow"/);
    const body = text.slice(text.indexOf("export function PanelActions"));
    expect(body.slice(0, body.indexOf("\nexport function SplitPane"))).toMatch(/<OverflowRow\b/);
    expect(text).not.toMatch(/<Menu\b/);
  });
});

// jsdom lays nothing out: each action row is as wide as the test says, each action in it takes
// 100px and the (...) 30px.
const room = { width: 0 };
const observers: ResizeObserverCallback[] = [];

class ResizeObserverMock {
  private readonly callback: ResizeObserverCallback;
  constructor(callback: ResizeObserverCallback) {
    this.callback = callback;
    observers.push(callback);
  }
  observe() {}
  unobserve() {}
  disconnect() {
    observers.splice(observers.indexOf(this.callback), 1);
  }
}

const ACTIONS = ["edit", "refresh", "replace", "duplicate", "remove"];

/** `onDelete`: the last action is the panel's Delete (PanelDelete), not a plain button. `count`:
 * how many of the actions before it the panel has. */
function Panel({ onDelete, count = 4 }: { onDelete?: () => Promise<void>; count?: number }) {
  return (
    <SplitPane
      testId="split"
      storageKey="provisa.test.panelHeadOverflow"
      labels={{
        panel: "Document",
        resize: "Resize",
        expand: "Enlarge",
        restore: "Restore",
        close: "Close",
        backToList: "Back",
      }}
      title="Shelter Policy"
      onClose={() => undefined}
      list={<div>list</div>}
    >
      <div>
        <PanelActions>
          <fieldset className="panel-action-set">
            <Group gap="xs">
              {ACTIONS.slice(0, count).map((id) => (
                <Tip key={id} text={`Do ${id}`} named>
                  <ActionIcon aria-label={`Do ${id}`} data-testid={`act-${id}`}>
                    <span />
                  </ActionIcon>
                </Tip>
              ))}
              {onDelete ? (
                <PanelDelete
                  itemKey="shelter"
                  title="Delete Shelter Policy?"
                  consequence="It is gone."
                  ariaLabel="Delete Shelter Policy"
                  testId="act-remove"
                  onDelete={onDelete}
                />
              ) : (
                <Button data-testid="act-remove">Remove</Button>
              )}
            </Group>
          </fieldset>
        </PanelActions>
        body
      </div>
    </SplitPane>
  );
}

const isRow = (el: HTMLElement) => el.classList.contains("panel-head-actions");

function contentWidth(row: HTMLElement): number {
  return [...(row.children as HTMLCollectionOf<HTMLElement>)]
    .filter((c) => c.style.display !== "none")
    .reduce((sum, c) => sum + (c.dataset.testid === "panel-actions-more" ? 30 : 100), 0);
}

beforeEach(() => {
  observers.length = 0;
  vi.stubGlobal("ResizeObserver", ResizeObserverMock);
  vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockImplementation(function (
    this: HTMLElement,
  ) {
    return isRow(this) ? room.width : 0;
  });
  vi.spyOn(HTMLElement.prototype, "scrollWidth", "get").mockImplementation(function (
    this: HTMLElement,
  ) {
    return isRow(this) ? Math.max(room.width, contentWidth(this)) : 0;
  });
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function resized(width: number) {
  room.width = width;
  act(() => {
    for (const callback of [...observers]) callback([], {} as ResizeObserver);
  });
}

/** The actions standing in the head's row, in order. */
function inRow(): string[] {
  const row = within(screen.getByTestId("split-actions")).getByTestId("panel-actions");
  return ACTIONS.filter((id) => row.querySelector(`[data-testid='act-${id}']`) !== null);
}

/** The actions moved into the (...) menu, in order. */
function inMenu(): string[] {
  const menu = screen.queryByTestId("panel-actions-menu");
  if (menu === null) return [];
  return ACTIONS.filter((id) => menu.querySelector(`[data-testid='act-${id}']`) !== null);
}

describe("a detail panel's head", () => {
  it("keeps every action beside the title when there is room", () => {
    room.width = 1000;
    render(<Panel />);
    expect(inRow()).toEqual(ACTIONS);
    expect(screen.queryByTestId("panel-actions-more")).toBeNull();
  });

  it("moves actions from the end into the (...) menu when narrow, and back when wide", () => {
    room.width = 260;
    render(<Panel />);
    // 2 actions (200px) and the (...) (30px) fit 260px; a third would not.
    expect(inRow()).toEqual(ACTIONS.slice(0, 2));
    expect(inMenu()).toEqual(ACTIONS.slice(2));
    // The title, expand and close never move.
    expect(screen.getByTestId("split-title")).toHaveTextContent("Shelter Policy");
    expect(screen.getByTestId("split-expand")).toBeInTheDocument();
    expect(screen.getByTestId("split-close")).toBeInTheDocument();
    resized(1000);
    expect(inRow()).toEqual(ACTIONS);
    expect(screen.queryByTestId("panel-actions-more")).toBeNull();
    resized(20);
    expect(inRow()).toEqual([]);
    expect(inMenu()).toEqual(ACTIONS);
  });

  // Replaced, it would lose a press a visitor has begun on it.
  it("keeps the same (...) button while the row lays itself out again", () => {
    room.width = 400;
    const { rerender } = render(<Panel />);
    expect(inMenu()).toEqual(ACTIONS.slice(3));
    const more = screen.getByTestId("panel-actions-more");
    // Wider, by less than the last two actions need.
    resized(480);
    expect(inMenu()).toEqual(ACTIONS.slice(4));
    resized(490);
    expect(screen.getByTestId("panel-actions-more")).toBe(more);
    // An action goes and comes back.
    room.width = 340;
    rerender(<Panel count={3} />);
    expect(screen.getByTestId("panel-actions-more")).toBe(more);
    rerender(<Panel />);
    expect(screen.getByTestId("panel-actions-more")).toBe(more);
    expect(more).toBeVisible();
    // Everything fits: it goes.
    resized(1000);
    expect(inRow()).toEqual(ACTIONS);
    expect(screen.queryByTestId("panel-actions-more")).toBeNull();
  });

  it("names each icon action it moves into the menu", () => {
    room.width = 20;
    render(<Panel />);
    fireEvent.click(screen.getByTestId("panel-actions-more"));
    const menu = screen.getByTestId("panel-actions-menu");
    expect(within(menu).getByText("Do edit")).toBeInTheDocument();
    expect(within(menu).getByText("Do duplicate")).toBeInTheDocument();
    // A text button is named by its own text, once.
    expect(within(menu).getAllByText("Remove")).toHaveLength(1);
  });

  it("deletes from the (...) menu, its actions disabled while the delete runs", async () => {
    room.width = 20;
    let finish: () => void = () => undefined;
    const onDelete = vi.fn(
      () =>
        new Promise<void>((resolve) => {
          finish = resolve;
        }),
    );
    render(<Panel onDelete={onDelete} />);
    fireEvent.click(screen.getByTestId("panel-actions-more"));
    const menu = screen.getByTestId("panel-actions-menu");
    expect(within(menu).getByText("Delete Shelter Policy")).toBeInTheDocument();
    fireEvent.click(within(menu).getByTestId("act-remove"));
    fireEvent.click(await screen.findByTestId("act-remove-confirm-dialog-confirm"));
    await waitFor(() => expect(onDelete).toHaveBeenCalledTimes(1));
    // The head's fieldset does not reach the menu, drawn outside it: the menu's own does.
    await waitFor(() =>
      expect(menu.querySelector("[data-testid='act-edit']")!.closest("fieldset")).toBeDisabled(),
    );
    await act(async () => finish());
  });
});

/** A panel whose head holds only `children`, all of it in the (...) menu. */
function InMenu({ children }: { children: ReactNode }) {
  return (
    <SplitPane
      testId="split"
      storageKey="provisa.test.panelHeadOverflow"
      labels={{
        panel: "Table",
        resize: "Resize",
        expand: "Enlarge",
        restore: "Restore",
        close: "Close",
        backToList: "Back",
      }}
      title="orders"
      onClose={() => undefined}
      list={<div>list</div>}
    >
      <PanelActions>{children}</PanelActions>
    </SplitPane>
  );
}

/** A toggle that asks something first, in a popover of its own (TermPiiToggle's shape). */
function AskingToggle({ onSave }: { onSave: () => void }) {
  const [asking, setAsking] = useState(false);
  return (
    <Popover opened={asking} onChange={setAsking} transitionProps={{ duration: 0 }}>
      <Popover.Target>
        <span>
          <PanelToggle
            label="Personal data"
            on={false}
            tip="Mark it"
            icon={<span />}
            onToggle={() => setAsking(true)}
            testId="act-ask"
          />
        </span>
      </Popover.Target>
      <Popover.Dropdown onClick={(e) => e.stopPropagation()}>
        <button data-testid="ask-save" onClick={onSave}>
          Save
        </button>
      </Popover.Dropdown>
    </Popover>
  );
}

// The actions of a panel keep their click from the list row the panel may stand under, so the
// click never bubbles to the menu.
describe("an action chosen in a detail panel's (...) menu", () => {
  function openMenu(): HTMLElement {
    fireEvent.click(screen.getByTestId("panel-actions-more"));
    expect(isOpen()).toBe(true);
    return screen.getByTestId("panel-actions-menu");
  }
  // Read from the (...) button: jsdom positions nothing, so Mantine comes to hide an open menu.
  const isOpen = () =>
    screen.getByTestId("panel-actions-more").getAttribute("aria-expanded") === "true";

  it("runs once and closes the menu, though it stops its click", () => {
    room.width = 20;
    const onEdit = vi.fn();
    render(
      <InMenu>
        <ActionIcon
          aria-label="Edit orders"
          data-testid="act-edit"
          onClick={(e) => {
            e.stopPropagation();
            onEdit();
          }}
        >
          <span />
        </ActionIcon>
      </InMenu>,
    );
    const menu = openMenu();
    fireEvent.click(screen.getByTestId("act-edit"));
    expect(onEdit).toHaveBeenCalledTimes(1);
    expect(isOpen()).toBe(false);
    // Its name, beside its icon, is the same action.
    openMenu();
    fireEvent.click(within(menu).getByText("Edit orders"));
    expect(onEdit).toHaveBeenCalledTimes(2);
    expect(isOpen()).toBe(false);
  });

  it("closes the menu for a toggle", () => {
    room.width = 20;
    const onToggle = vi.fn();
    render(
      <InMenu>
        <PanelToggle
          label="Exclude"
          on={false}
          tip="Exclude it"
          icon={<span />}
          onToggle={onToggle}
          testId="act-toggle"
        />
      </InMenu>,
    );
    openMenu();
    fireEvent.click(screen.getByTestId("act-toggle"));
    expect(onToggle).toHaveBeenCalledTimes(1);
    expect(isOpen()).toBe(false);
  });

  it("keeps the menu for an action that opens a popover, which stands by it", async () => {
    room.width = 20;
    const onSave = vi.fn();
    render(
      <InMenu>
        <AskingToggle onSave={onSave} />
      </InMenu>,
    );
    openMenu();
    fireEvent.click(screen.getByTestId("act-ask"));
    const save = await screen.findByTestId("ask-save");
    expect(isOpen()).toBe(true);
    // The popover's own buttons are the popover's: one that finds a problem says so in it.
    fireEvent.click(save);
    expect(onSave).toHaveBeenCalledTimes(1);
    expect(isOpen()).toBe(true);
  });

  it("leaves a click on the ground of the form an action opens to the form", () => {
    room.width = 20;
    const onToggle = vi.fn();
    render(
      <InMenu>
        <span>
          <PanelToggle
            label="Personal data"
            on={false}
            tip="Mark it"
            icon={<span />}
            onToggle={onToggle}
            testId="act-ask"
          />
          <div data-testid="ask-form">Why?</div>
        </span>
      </InMenu>,
    );
    const menu = openMenu();
    fireEvent.click(screen.getByTestId("ask-form"));
    expect(onToggle).not.toHaveBeenCalled();
    expect(isOpen()).toBe(true);
    // The action's name still runs it, once.
    fireEvent.click(within(menu).getByText("Personal data"));
    expect(onToggle).toHaveBeenCalledTimes(1);
  });

  it("does not run a disabled action from its name", () => {
    room.width = 20;
    const onToggle = vi.fn();
    render(
      <InMenu>
        <PanelToggle
          label="Exclude"
          on={false}
          tip="Not now"
          icon={<span />}
          onToggle={onToggle}
          disabled
          testId="act-toggle"
        />
      </InMenu>,
    );
    const menu = openMenu();
    fireEvent.click(within(menu).getByText("Exclude"));
    expect(onToggle).not.toHaveBeenCalled();
    expect(isOpen()).toBe(true);
  });
});
