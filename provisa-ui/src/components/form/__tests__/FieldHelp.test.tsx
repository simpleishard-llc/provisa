// Copyright (c) 2026 Kenneth Stott
// Canary: e2a7c4f9-1b3d-4e86-9f50-6d8b2a0c7e13
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// Maintainer 2026-11-28: every field-level (?) ends with a "Read the documentation" link that
// opens the docs section explaining the field in a new tab.

import { describe, expect, it } from "vitest";
import { Checkbox, TextInput } from "@mantine/core";
import userEvent from "@testing-library/user-event";
import { fireEvent, render, screen, waitFor } from "../../../test-utils/render";
import { FormField, FormLayout } from "../FormLayout";
import { FieldHelp } from "../FieldHelp";
import { STAY_OPEN_CLOSE_DELAY_MS } from "../../useStayOpen";
import { CollapsibleSection } from "../../../pages/tables/CollapsibleSection";

describe("a field's (?)", () => {
  it("opens on a click and links the field's docs section in a new tab", async () => {
    render(
      <FormLayout>
        <FormField size="medium" docs="configuration/#cache" help="How long an answer is kept.">
          <TextInput label="Cache TTL" />
        </FormField>
      </FormLayout>,
    );
    await userEvent.click(screen.getByRole("img", { name: "How long an answer is kept." }));
    // jsdom lays nothing out: every box is 0x0 at the origin, so once the library has placed the
    // card it takes the icon for one scrolled out of view and hides the card (display: none). The
    // card is drawn only while open, so the link being there is the card being open; it is read
    // with hidden elements included, or the test races the placement.
    const link = await screen.findByRole("link", { name: "Read the documentation", hidden: true });
    expect(link).toHaveAttribute("href", "/docs?page=configuration/#cache");
    expect(link).toHaveAttribute("target", "_blank");
    expect(link).toHaveAttribute("rel", "noopener noreferrer");
    // The card holds the help itself before the link.
    expect(link.parentElement).toHaveTextContent("How long an answer is kept.");
  });

  it("stays open while the pointer moves from the icon onto the card", async () => {
    render(<FieldHelp text="Kept for this long." docs="configuration/#cache" testId="fh" />);
    const icon = screen.getByTestId("fh");
    fireEvent.mouseEnter(icon);
    const card = await screen.findByTestId("fh-card");
    fireEvent.mouseLeave(icon);
    fireEvent.mouseEnter(card);
    // Past the close delay the card is still there, the pointer on it.
    await new Promise((r) => setTimeout(r, STAY_OPEN_CLOSE_DELAY_MS * 2));
    expect(screen.getByTestId("fh-docs")).toHaveAttribute("target", "_blank");
    fireEvent.mouseLeave(card);
    await waitFor(() => expect(screen.queryByTestId("fh-card")).not.toBeInTheDocument());
  });

  it("pinned by a click, closes on Escape from the icon", async () => {
    render(<FieldHelp text="Kept for this long." docs="configuration/#cache" testId="fh" />);
    await userEvent.click(screen.getByTestId("fh"));
    expect(await screen.findByTestId("fh-card")).toBeInTheDocument();
    fireEvent.keyDown(screen.getByTestId("fh"), { key: "Escape" });
    await waitFor(() => expect(screen.queryByTestId("fh-card")).not.toBeInTheDocument());
  });

  it("pressed inside a tick's label, does not tick the box", async () => {
    render(
      <FormLayout>
        <FormField size="short" docs="configuration/#cache" help="Serve only what is fresh.">
          <Checkbox label="Fresh only" />
        </FormField>
      </FormLayout>,
    );
    const box = screen.getByRole("checkbox", { name: "Fresh only" });
    await userEvent.click(screen.getByRole("img", { name: "Serve only what is fresh." }));
    expect(box).not.toBeChecked();
    // Hidden elements included: see the first test.
    expect(
      await screen.findByRole("link", { name: "Read the documentation", hidden: true }),
    ).toHaveAttribute("target", "_blank");
  });

  it("in a section's heading, opens its card without folding the section", async () => {
    render(
      <CollapsibleSection
        title="Time travel"
        testId="tt"
        info={{
          label: "About time travel",
          text: "Read the table as it stood.",
          docs: "configuration/#views-with-history-time-travel",
        }}
      >
        <span>section body</span>
      </CollapsibleSection>,
    );
    await userEvent.click(screen.getByTestId("tt-info"));
    await screen.findByTestId("tt-info-card");
    // jsdom lays nothing out, so the library takes an icon in a heading for one scrolled out of
    // view and keeps its card undisplayed: the link is read by its test id, not by its role.
    const link = screen.getByTestId("tt-info-docs");
    expect(link).toHaveAttribute(
      "href",
      "/docs?page=configuration/#views-with-history-time-travel",
    );
    expect(link).toHaveAttribute("target", "_blank");
    expect(screen.getByTestId("tt-toggle")).toHaveAttribute("aria-expanded", "false");
  });
});
