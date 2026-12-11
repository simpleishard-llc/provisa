// Copyright (c) 2026 Kenneth Stott
// Canary: 4f1a7c3e-8b2d-4e6a-9c0f-3d5b7a1e9c28
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.

// REQ-2282 (amended 2026-12-02): the org's setting for the types the statistical model detects in
// prose, on the Entities page's Settings tab. Asserted here: each type is a built-in text entity
// shown as "<Type> (from text)" with its handling (add, review, ignore) and the optional entity it
// also resolves against; the intro says spaCy finds these names and each type is its own entity;
// an administrator saves the setting; an ignored type resolves against nothing; a reader without
// the right changes nothing; the scanner's status line, with Scan now for a steward.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, within } from "../../../test-utils/render";
import userEvent from "@testing-library/user-event";
import type { TextScanSettings } from "../../../api/entityText";

const api = vi.hoisted(() => ({
  fetchTextScanSettings: vi.fn(),
  saveTextScanSettings: vi.fn(),
  fetchTextScanStatus: vi.fn(),
  scanTextNow: vi.fn(),
}));
vi.mock("../../../api/entityText", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/entityText")>()),
  ...api,
}));

import { TextScanLine, TextScanSettingsForm } from "../EntityTextScan";

const settings = (canEdit: boolean): TextScanSettings => ({
  types: [
    {
      type: "organization",
      entity: "text_organization",
      labels: ["ORG"],
      handling: "add",
      resolve_against: "company",
    },
    {
      type: "person",
      entity: "text_person",
      labels: ["PERSON"],
      handling: "review",
      resolve_against: null,
    },
    { type: "law", entity: "text_law", labels: ["LAW"], handling: "ignore", resolve_against: null },
  ],
  placement: "server",
  budget: 200,
  entities: ["company", "customer"],
  can_edit: canEdit,
});

/** The options of the dropdown a Select input controls. */
const optionsOf = async (input: HTMLElement) => {
  await userEvent.click(input);
  const id = input.getAttribute("aria-controls");
  expect(id).not.toBeNull();
  return within(document.getElementById(id as string) as HTMLElement);
};

const saved = (types: TextScanSettings["types"]) =>
  types.map(({ type, handling, resolve_against }) => ({ type, handling, resolve_against }));

beforeEach(() => {
  vi.clearAllMocks();
});

describe("TextScanSettingsForm", () => {
  it("shows each type as its text entity with its handling and the entity it resolves against", async () => {
    api.fetchTextScanSettings.mockResolvedValue(settings(true));
    render(<TextScanSettingsForm />);
    const org = await screen.findByTestId("text-scan-handling-organization");
    expect(org).toHaveValue("Add");
    expect(screen.getByText("Organization (from text)")).toBeInTheDocument();
    expect(screen.getByText("Person (from text)")).toBeInTheDocument();
    expect(screen.getByTestId("text-scan-handling-person")).toHaveValue("Review");
    expect(screen.getByTestId("text-scan-resolve-organization")).toHaveValue("company");
    expect(screen.getByTestId("text-scan-resolve-person")).toHaveValue("");
    // An ignored type resolves against nothing.
    expect(screen.getByTestId("text-scan-resolve-law")).toBeDisabled();
    // Maintainer 2026-12-09 (REQ-2281): the section's explanation is behind the (?) beside its
    // title, and each field's behind its own (?); none is prose on the page.
    const intro = screen.getByRole("img", { name: /statistical model \(spaCy\)/ });
    expect(intro.getAttribute("aria-label")).toMatch(
      /Each type it detects is an entity of its own/,
    );
    expect(intro.closest(".panel-section__title")).toHaveTextContent("Entity types");
    expect(screen.queryByText(/statistical model \(spaCy\)/)).toBeNull();
    for (const help of [
      "Add each name found, send new names to review, or ignore this type.",
      "A mention matching one of this entity's rows links to it.",
      "Where the statistical model runs.",
      "Texts scanned afresh per cycle.",
    ]) {
      expect(screen.getAllByRole("img", { name: help }).length).toBeGreaterThan(0);
      expect(screen.queryByText(help)).toBeNull();
    }
    // Every handling is offered.
    const options = await optionsOf(org);
    expect(options.getAllByRole("option", { hidden: true }).map((o) => o.textContent)).toEqual([
      "Add",
      "Review",
      "Ignore",
    ]);
  });

  it("links every (?) to the Text scanning section of the ontology page", async () => {
    api.fetchTextScanSettings.mockResolvedValue(settings(true));
    render(<TextScanSettingsForm />);
    await screen.findByTestId("text-scan-handling-organization");
    for (const help of [
      "Add each name found, send new names to review, or ignore this type.",
      "A mention matching one of this entity's rows links to it.",
      "Where the statistical model runs.",
      "Texts scanned afresh per cycle.",
    ]) {
      await userEvent.click(screen.getAllByRole("img", { name: help })[0]);
      const links = await screen.findAllByRole("link", {
        name: "Read the documentation",
        hidden: true,
      });
      expect(links.map((l) => l.getAttribute("href"))).toContain(
        "/docs?page=ontology/#text-scanning",
      );
      await userEvent.keyboard("{Escape}");
    }
  });

  it("saves each type's handling and entity, the placement and the budget", async () => {
    api.fetchTextScanSettings.mockResolvedValue(settings(true));
    api.saveTextScanSettings.mockResolvedValue(settings(true));
    render(<TextScanSettingsForm />);
    await userEvent.click(await screen.findByTestId("text-scan-save"));
    expect(api.saveTextScanSettings).toHaveBeenCalledWith({
      types: saved(settings(true).types),
      placement: "server",
      budget: 200,
    });
  });

  it("changes a type's handling and clears the entity it resolves against", async () => {
    api.fetchTextScanSettings.mockResolvedValue(settings(true));
    api.saveTextScanSettings.mockResolvedValue(settings(true));
    render(<TextScanSettingsForm />);
    const options = await optionsOf(await screen.findByTestId("text-scan-handling-person"));
    await userEvent.click(options.getByRole("option", { name: "Ignore", hidden: true }));
    const row = screen.getByTestId("text-scan-type-organization");
    const clear = row.querySelector("button");
    expect(clear).not.toBeNull();
    await userEvent.click(clear as HTMLButtonElement);
    await userEvent.click(screen.getByTestId("text-scan-save"));
    expect(api.saveTextScanSettings).toHaveBeenCalledWith(
      expect.objectContaining({
        types: [
          { type: "organization", handling: "add", resolve_against: null },
          { type: "person", handling: "ignore", resolve_against: null },
          { type: "law", handling: "ignore", resolve_against: null },
        ],
      }),
    );
  });

  it("a reader without the right changes nothing", async () => {
    api.fetchTextScanSettings.mockResolvedValue(settings(false));
    render(<TextScanSettingsForm />);
    expect(await screen.findByTestId("text-scan-handling-organization")).toBeDisabled();
    expect(screen.getByTestId("text-scan-resolve-organization")).toBeDisabled();
    expect(screen.queryByTestId("text-scan-save")).not.toBeInTheDocument();
  });
});

describe("TextScanLine", () => {
  it("shows the status line and scans now for a steward", async () => {
    api.fetchTextScanStatus.mockResolvedValue({
      line: "Text scan: 0 of 1 items current",
      items: [],
      can_scan: true,
    });
    api.scanTextNow.mockResolvedValue({
      line: "Text scan: 1 of 1 items current",
      items: [],
      can_scan: true,
    });
    render(<TextScanLine />);
    const line = await screen.findByTestId("text-scan-line");
    expect(within(line).getByTestId("text-scan-status")).toHaveTextContent("0 of 1 items current");
    await userEvent.click(within(line).getByTestId("text-scan-now"));
    expect(await screen.findByText("Text scan: 1 of 1 items current")).toBeInTheDocument();
  });

  it("offers no scan to a reader", async () => {
    api.fetchTextScanStatus.mockResolvedValue({
      line: "Text scan: nothing is tagged natural_language",
      items: [],
      can_scan: false,
    });
    render(<TextScanLine />);
    expect(await screen.findByTestId("text-scan-status")).toBeInTheDocument();
    expect(screen.queryByTestId("text-scan-now")).not.toBeInTheDocument();
  });
});
