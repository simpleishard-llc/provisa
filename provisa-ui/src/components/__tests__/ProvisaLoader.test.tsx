// Copyright (c) 2026 Kenneth Stott
// Canary: 67ed703f-38ee-45ae-9430-3cdcc93aecb1
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1430 (amended 2026-12-26, A PROVISA SPINNER): the theme registers the Provisa loader as
// Mantine's Loader type, so a Loader draws the Provisa mark in the theme colour, and reduced motion
// makes it pulse instead of spin. (Amended 2026-12-28, SMALL SPINNERS ARE THE STANDARD ONE): below
// the medium size, and inside a loading button or icon button, it is Mantine's standard loader.

import { ActionIcon, Button, Loader } from "@mantine/core";
import { afterEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "../../test-utils/render";
import { PageLoading } from "../PageLoading";

const prefersReduced = (reduce: boolean) =>
  vi.spyOn(window, "matchMedia").mockImplementation(
    (query: string) =>
      ({
        matches: reduce && query.includes("prefers-reduced-motion: reduce"),
        media: query,
        onchange: null,
        addListener: () => {},
        removeListener: () => {},
        addEventListener: () => {},
        removeEventListener: () => {},
        dispatchEvent: () => false,
      }) as MediaQueryList,
  );

// The app's own providers: its theme (which registers the loader) and its i18n.
const inTheme = (ui: React.ReactElement) => render(ui);

describe("the Provisa loader", () => {
  afterEach(() => vi.restoreAllMocks());

  it("is the theme's Loader: a plain <Loader /> draws the Provisa mark, spinning", () => {
    prefersReduced(false);
    inTheme(<Loader data-testid="l" />);
    const root = screen.getByTestId("l");
    expect(root).toHaveAttribute("data-provisa-loader");
    expect(root).toHaveAttribute("data-motion", "spin");
    const svg = root.querySelector("svg")!;
    expect(svg).toHaveAttribute("aria-hidden", "true");
    expect(svg.querySelector(".pl-stem")).not.toBeNull();
    expect(svg.querySelector(".pl-arc")).not.toBeNull();
    expect(svg.querySelector(".pl-dot")).not.toBeNull();
  });

  it("keeps Mantine's root class so size and colour come from --loader-size and --loader-color", () => {
    prefersReduced(false);
    inTheme(<Loader size="lg" color="red" data-testid="l" />);
    const root = screen.getByTestId("l");
    expect(root).toHaveAttribute("data-provisa-loader");
    expect(root.className).toContain(Loader.classes.root);
    expect(root.style.getPropertyValue("--loader-size")).not.toBe("");
    expect(root.style.getPropertyValue("--loader-color")).not.toBe("");
  });

  it.each([undefined, "md", 56])("pulses at size %s when motion is reduced", async (size) => {
    prefersReduced(true);
    inTheme(<Loader size={size} data-testid="l" />);
    await waitFor(() => expect(screen.getByTestId("l")).toHaveAttribute("data-motion", "pulse"));
  });

  it.each(["md", "lg", "xl", 36, 56, "36px", "3rem"])("is drawn at size %s", (size) => {
    prefersReduced(false);
    inTheme(<Loader size={size} data-testid="l" />);
    const root = screen.getByTestId("l");
    expect(root).toHaveAttribute("data-provisa-loader");
    expect(root).not.toHaveClass(Loader.classes.ovalLoader);
  });

  it.each(["xs", "sm", 10, 14, 35, "14px", "2rem"])(
    "gives way to the standard loader at size %s, which keeps its size and colour",
    (size) => {
      prefersReduced(false);
      inTheme(<Loader size={size} color="red" data-testid="l" />);
      const root = screen.getByTestId("l");
      expect(root).not.toHaveAttribute("data-provisa-loader");
      expect(root).toHaveClass(Loader.classes.root, Loader.classes.ovalLoader);
      expect(root.style.getPropertyValue("--loader-size")).not.toBe("");
      expect(root.style.getPropertyValue("--loader-color")).not.toBe("");
    },
  );

  it("is what the page loader shows", () => {
    prefersReduced(false);
    inTheme(<PageLoading message="Loading sources" />);
    expect(
      screen.getByTestId("page-loading").querySelector("[data-provisa-loader]"),
    ).not.toBeNull();
  });

  it.each([
    ["button", <Button loading>Save</Button>],
    ["icon button", <ActionIcon loading aria-label="Refresh" />],
  ])("gives way to the standard loader in a loading %s", (_name, control) => {
    prefersReduced(false);
    inTheme(control);
    const button = screen.getByRole("button");
    expect(button.querySelector("[data-provisa-loader]")).toBeNull();
    expect(button.querySelector(`.${Loader.classes.ovalLoader}`)).not.toBeNull();
  });
});
