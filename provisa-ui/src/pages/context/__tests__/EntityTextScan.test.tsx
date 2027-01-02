// Copyright (c) 2026 Kenneth Stott
// Canary: 4f1a7c3e-8b2d-4e6a-9c0f-3d5b7a1e9c28
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.

// REQ-2282 (amended 2026-12-02): the org's setting for the types the statistical model detects in
// prose, on the Entities page's Settings tab. Asserted here: each type is a built-in text entity
// shown as "<Type>" with its handling (add, review, ignore) and the optional entity it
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
      own: null,
      labels: ["ORG"],
      handling: "add",
      resolve_against: ["company", "customer"],
    },
    {
      type: "person",
      entity: "text_person",
      own: null,
      labels: ["PERSON"],
      handling: "review",
      resolve_against: [],
    },
    {
      type: "law",
      entity: "text_law",
      own: null,
      labels: ["LAW"],
      handling: "ignore",
      resolve_against: [],
    },
  ],
  placement: "server",
  budget: 200,
  interval_minutes: 5,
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
  it("shows each type as its text entity with its handling and the entities it resolves against, in order", async () => {
    api.fetchTextScanSettings.mockResolvedValue(settings(true));
    render(<TextScanSettingsForm />);
    const org = await screen.findByTestId("text-scan-handling-organization");
    expect(org).toHaveValue("Add");
    expect(screen.getByText("Organization")).toBeInTheDocument();
    expect(screen.getByText("Person")).toBeInTheDocument();
    expect(screen.getByTestId("text-scan-handling-person")).toHaveValue("Review");
    expect(
      [
        ...screen
          .getByTestId("text-scan-type-organization")
          .querySelectorAll(".mantine-MultiSelect-pill"),
      ].map((pill) => pill.textContent),
    ).toEqual(["company", "customer"]);
    expect(screen.getByTestId("text-scan-resolve-person")).toHaveAttribute(
      "placeholder",
      "No entity",
    );
    // An ignored type resolves against nothing.
    expect(screen.getByTestId("text-scan-resolve-law")).toBeDisabled();
    // Maintainer 2026-12-09 (REQ-2281): the section's explanation is behind the (?) beside its
    // title, and each field's behind its own (?); none is prose on the page.
    const intro = screen.getByRole("img", { name: /statistical model \(spaCy\)/ });
    expect(intro.getAttribute("aria-label")).toMatch(
      /The first name added to a type makes a glossary term, such as Person, and an entity/,
    );
    expect(intro.closest(".panel-section__title")).toHaveTextContent("Entity types");
    expect(screen.queryByText(/statistical model \(spaCy\)/)).toBeNull();
    for (const help of [
      "Add new names and review only the ambiguous ones, review every new name, or ignore this type.",
      "A name links to the row it matches in each of these entities. The first is offered first in review.",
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
      "Add new names and review only the ambiguous ones, review every new name, or ignore this type.",
      "A name links to the row it matches in each of these entities. The first is offered first in review.",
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
      interval_minutes: 5,
    });
  });

  it("saves how many minutes pass between scans", async () => {
    api.fetchTextScanSettings.mockResolvedValue(settings(true));
    api.saveTextScanSettings.mockResolvedValue(settings(true));
    render(<TextScanSettingsForm />);
    const field = await screen.findByTestId("text-scan-interval");
    await userEvent.clear(field);
    await userEvent.type(field, "60");
    await userEvent.click(screen.getByTestId("text-scan-save"));
    expect(api.saveTextScanSettings).toHaveBeenCalledWith(
      expect.objectContaining({ interval_minutes: 60 }),
    );
  });

  it("changes a type's handling and takes an entity off the list it resolves against", async () => {
    api.fetchTextScanSettings.mockResolvedValue(settings(true));
    api.saveTextScanSettings.mockResolvedValue(settings(true));
    render(<TextScanSettingsForm />);
    const options = await optionsOf(await screen.findByTestId("text-scan-handling-person"));
    await userEvent.click(options.getByRole("option", { name: "Ignore", hidden: true }));
    // Backspace takes the last entity off the list; the rest keep their order.
    await userEvent.type(screen.getByTestId("text-scan-resolve-organization"), "{Backspace}");
    await userEvent.click(screen.getByTestId("text-scan-save"));
    expect(api.saveTextScanSettings).toHaveBeenCalledWith(
      expect.objectContaining({
        types: [
          { type: "organization", handling: "add", resolve_against: ["company"] },
          { type: "person", handling: "ignore", resolve_against: [] },
          { type: "law", handling: "ignore", resolve_against: [] },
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
