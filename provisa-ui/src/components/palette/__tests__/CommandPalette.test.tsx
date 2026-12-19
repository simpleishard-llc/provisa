// Copyright (c) 2026 Kenneth Stott
// Canary: 0c9e4f27-8b16-4d3a-a5e2-7f1b3d6c9e84
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 14: Cmd/Ctrl+K opens the command palette on every screen; it jumps to the pages the
// person may open, runs the commands of the page on screen, and opens the objects the server's
// name search finds, each only where the person may open the page it is on.

import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { Button } from "@mantine/core";
import { useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render } from "../../../test-utils/render";
import { PageActions } from "../../PageActions";
import { PageCommand } from "../../PageCommand";
import { CommandPalette } from "../CommandPalette";
import { palette } from "../paletteStore";

const auth = vi.hoisted(() => ({
  capabilities: ["source_registration", "table_registration"] as string[],
  billing: false,
}));
vi.mock("../../../context/AuthContext", () => ({ useAuth: () => auth }));

function Location() {
  const { pathname, search } = useLocation();
  return <div data-testid="location">{pathname + search}</div>;
}

const fetchSpy = vi.spyOn(globalThis, "fetch");

function answer(results: unknown[]) {
  fetchSpy.mockResolvedValue(new Response(JSON.stringify({ results }), { status: 200 }));
}

beforeEach(() => {
  auth.capabilities = ["source_registration", "table_registration"];
  answer([]);
});

afterEach(() => {
  act(() => palette.close());
  fetchSpy.mockReset();
});

async function type(text: string) {
  const search = await screen.findByPlaceholderText("Go to a page or object, or run a command");
  fireEvent.change(search, { target: { value: text } });
}

describe("CommandPalette", () => {
  it("opens on Cmd+K and on Ctrl+K", async () => {
    render(<CommandPalette />);
    expect(screen.queryByPlaceholderText(/Go to a page/)).toBeNull();
    fireEvent.keyDown(document.documentElement, { key: "k", metaKey: true });
    expect(await screen.findByPlaceholderText(/Go to a page/)).toBeInTheDocument();
    act(() => palette.close());
    await waitFor(() => expect(screen.queryByPlaceholderText(/Go to a page/)).toBeNull());
    fireEvent.keyDown(document.documentElement, { key: "k", ctrlKey: true });
    expect(await screen.findByPlaceholderText(/Go to a page/)).toBeInTheDocument();
  });

  it("offers only the pages the person may open, and goes to the one chosen", async () => {
    render(
      <>
        <CommandPalette />
        <Location />
      </>,
    );
    act(() => palette.open());
    await type("sour");
    const pages = await screen.findAllByTestId("command-palette-page");
    expect(pages.map((p) => p.getAttribute("data-to"))).toEqual(["/sources"]);
    await type("roles");
    await waitFor(() => expect(screen.queryAllByTestId("command-palette-page")).toHaveLength(0));
    await type("sour");
    fireEvent.click(await screen.findByTestId("command-palette-page"));
    expect(screen.getByTestId("location")).toHaveTextContent("/sources");
  });

  it("finds objects by the server's name search, linking each to its panel", async () => {
    answer([
      { kind: "table", id: "12", name: "orders", detail: "sales" },
      { kind: "role", id: "order_clerk", name: "order_clerk", detail: null },
    ]);
    render(
      <>
        <CommandPalette />
        <Location />
      </>,
    );
    act(() => palette.open());
    await type("ord");
    const objects = await screen.findAllByTestId("command-palette-object");
    // The role's page (Security > Roles) is not one this person opens: it is left out.
    expect(objects.map((o) => o.getAttribute("data-to"))).toEqual(["/tables?table=12"]);
    expect(within(objects[0]).getByText("Table · sales")).toBeInTheDocument();
    const [url] = fetchSpy.mock.calls.at(-1) as [string];
    expect(url).toContain("/admin/names?q=ord");
    fireEvent.click(objects[0]);
    expect(screen.getByTestId("location")).toHaveTextContent("/tables?table=12");
  });

  it("says why when the name search fails", async () => {
    fetchSpy.mockResolvedValue(
      new Response(JSON.stringify({ detail: "engine asleep" }), { status: 503 }),
    );
    render(<CommandPalette />);
    act(() => palette.open());
    await type("ord");
    expect(await screen.findByTestId("command-palette-error")).toHaveTextContent("engine asleep");
  });

  it("runs a command of the page on screen", async () => {
    const pressed = vi.fn();
    render(
      <>
        <CommandPalette />
        <PageActions>
          <PageCommand description="Register a new source." docs="sources/">
            <Button onClick={pressed}>Add source</Button>
          </PageCommand>
        </PageActions>
      </>,
    );
    act(() => palette.open());
    await type("add");
    const command = await screen.findByTestId("command-palette-command");
    expect(command).toHaveTextContent("Add source");
    expect(command).toHaveTextContent("Register a new source.");
    fireEvent.click(command);
    expect(pressed).toHaveBeenCalledTimes(1);
  });
});
