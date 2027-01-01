// Copyright (c) 2026 Kenneth Stott
// Canary: 47e8339e-284f-4254-8a31-59e4f8b2ea80
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2234 / REQ-2277: a source's setup flow puts Finish later at its panel head's end, in the
// (...) menu when the head is short of room. The e2e kafka registry case (run 51600772101) chose
// it there at the moment the setup's Register tables form picked the source's table: the label
// beside it ("Register 0 tables" -> "Register 1 table") narrowed, its row widened, and the row
// tried Finish later back in the row. The menu closed as the click came down (its capture), React
// drew that close before the click reached the button, the row moved Finish later out of the menu
// in the same pass, and the button the click was on was gone: the setup stayed open and its source
// was never read. An open menu, and the click that closes it, keep what the menu holds.

import { useState } from "react";
import { flushSync } from "react-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Button } from "@mantine/core";
import { act, fireEvent, render, screen, waitFor, within } from "../test-utils/render";
import { PanelActions, SplitPane } from "../components/list/SplitPane";

// jsdom lays nothing out: the head's action row is as wide as the test says, Finish later takes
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

/** The head's row widened (the label beside it narrowed), and its observers told. */
function widened(width: number) {
  room.width = width;
  act(() => {
    for (const callback of [...observers]) callback([], {} as ResizeObserver);
  });
}

/** A setup flow's panel: its command bar holds Finish later alone. */
function SetupPanel({ onFinishLater }: { onFinishLater: () => void }) {
  return (
    <SplitPane
      testId="split"
      storageKey="provisa.test.sourceSetupFinishLater"
      labels={{
        panel: "Source",
        resize: "Resize",
        expand: "Enlarge",
        restore: "Restore",
        close: "Close",
        backToList: "Back",
      }}
      title="e2e_kafka_registry"
      onClose={() => undefined}
      list={<div>list</div>}
    >
      <div>
        <PanelActions>
          <Button
            className="panel-head-end"
            onClick={onFinishLater}
            data-testid="source-setup-finish-later"
          >
            Finish later
          </Button>
        </PanelActions>
        setup
      </div>
    </SplitPane>
  );
}

const more = () => screen.getByTestId("panel-actions-more");
const isOpen = () => more().getAttribute("aria-expanded") === "true";
const inMenu = () =>
  within(screen.getByTestId("panel-actions-menu")).queryByTestId("source-setup-finish-later");
const inRow = () =>
  within(screen.getByTestId("panel-actions")).queryByTestId("source-setup-finish-later");

function openMenu(): HTMLElement {
  fireEvent.click(more());
  expect(isOpen()).toBe(true);
  const finishLater = inMenu();
  expect(finishLater).not.toBeNull();
  return finishLater!;
}

describe("Finish later in the setup's (...) menu", () => {
  it("stays the same button while the menu is open and the head's row widens", () => {
    room.width = 20;
    render(<SetupPanel onFinishLater={() => undefined} />);
    const finishLater = openMenu();
    // Wide enough for it now: the open menu keeps it.
    widened(140);
    expect(inMenu()).toBe(finishLater);
    expect(isOpen()).toBe(true);
  });

  it("runs when chosen as the row widens: the menu's close is drawn before the click lands", () => {
    room.width = 20;
    const onFinishLater = vi.fn();
    render(<SetupPanel onFinishLater={onFinishLater} />);
    const finishLater = openMenu();
    // The label beside it has narrowed; the row has not been told yet, and reads its width the
    // next time it lays itself out.
    room.width = 140;
    // A browser runs React's pending work between the click's capture (where the menu closes) and
    // the button's own handler; jsdom does not, so the button's own listener draws it there.
    const drawNow = () => flushSync(() => undefined);
    finishLater.addEventListener("click", drawNow);
    fireEvent.click(finishLater);
    finishLater.removeEventListener("click", drawNow);
    expect(onFinishLater).toHaveBeenCalledTimes(1);
    expect(isOpen()).toBe(false);
  });

  it("comes back into the row once the menu has closed, when the row has room", async () => {
    room.width = 20;
    render(<SetupPanel onFinishLater={() => undefined} />);
    openMenu();
    widened(140);
    expect(inRow()).toBeNull();
    fireEvent.click(more());
    expect(isOpen()).toBe(false);
    await waitFor(() => expect(inRow()).not.toBeNull());
  });

  it("lays the row out again once released, after an action chosen in it removes itself", async () => {
    // Room for one action and the (...): Register tables stands in the row, the other two in the
    // menu.
    room.width = 200;
    function Head() {
      const [actions, setActions] = useState(["register", "skip", "finish"]);
      return (
        <SplitPane
          testId="split"
          storageKey="provisa.test.sourceSetupFinishLater"
          labels={{
            panel: "Source",
            resize: "Resize",
            expand: "Enlarge",
            restore: "Restore",
            close: "Close",
            backToList: "Back",
          }}
          title="e2e_kafka_registry"
          onClose={() => undefined}
          list={<div>list</div>}
        >
          <PanelActions>
            {actions.map((id) => (
              <Button
                key={id}
                onClick={() => setActions((held) => held.filter((x) => x !== id))}
                data-testid={`act-${id}`}
              >
                {id}
              </Button>
            ))}
          </PanelActions>
        </SplitPane>
      );
    }
    render(<Head />);
    fireEvent.click(more());
    expect(isOpen()).toBe(true);
    fireEvent.click(within(screen.getByTestId("panel-actions-menu")).getByTestId("act-finish"));
    expect(isOpen()).toBe(false);
    // Two actions fit the row's 200px with no (...): both stand in it once the menu lets go.
    await waitFor(() => expect(screen.queryByTestId("panel-actions-more")).toBeNull());
    const row = screen.getByTestId("panel-actions");
    expect(within(row).getByTestId("act-register")).toBeInTheDocument();
    expect(within(row).getByTestId("act-skip")).toBeInTheDocument();
  });
});
