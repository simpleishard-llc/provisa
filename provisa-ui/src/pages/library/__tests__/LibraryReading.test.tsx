// Copyright (c) 2026 Kenneth Stott
// Canary: 4e7b2d90-1a6c-4f38-b5e2-8c3f9a0d17b6
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2389 (amended 2026-12-19): a PDF's or plain text's detail panel says how its structure was read -- its
// reading profile and who decided it -- and a steward corrects the profile in a dialog.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "../../../test-utils/render";
import type { LibraryReading, ReadingProfile } from "../../../api/referenceLibrary";

const api = vi.hoisted(() => ({ correctReadingProfile: vi.fn() }));
vi.mock("../../../api/referenceLibrary", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/referenceLibrary")>()),
  ...api,
}));

import { CorrectReadingProfile, ReadingSummary } from "../LibraryReading";

const BY_MODEL: LibraryReading = {
  structure: "profile",
  profile: {
    source: "model",
    model: "anthropic:claude-haiku",
    refused: null,
    profile: {
      contents: { first_page: 1, last_page: 2 },
      index: null,
      levels: [{ size: 14, bold: true, caps: true }, { numbered: "1.2" }],
    },
  },
  correctable: true,
};

describe("a PDF's reading", () => {
  // A function a beforeEach returns is run as its teardown: mockReset returns the mock, so the
  // reset is a statement, not the hook's value.
  beforeEach(() => {
    api.correctReadingProfile.mockReset();
  });

  it("says what decided its structure, who decided its profile, and the profile", () => {
    render(<ReadingSummary reading={BY_MODEL} />);
    expect(screen.getByTestId("reflib-reading-structure")).toHaveTextContent("Its reading profile");
    expect(screen.getByTestId("reflib-reading-source")).toHaveTextContent(
      "Profile decided by anthropic:claude-haiku",
    );
    const profile = screen.getByTestId("reflib-reading-profile");
    expect(profile).toHaveTextContent("Table of contents: pages 1 to 2");
    expect(profile).toHaveTextContent("Index: none");
    expect(profile).toHaveTextContent("Level 1: 14 pt, bold, all capitals");
    expect(profile).toHaveTextContent("Level 2: numbered like 1.2");
  });

  it("says why the model's profile was not used", () => {
    render(
      <ReadingSummary
        reading={{
          structure: "position",
          profile: {
            source: "model",
            model: "m",
            profile: null,
            refused: "no line is set as its heading level 1",
          },
          correctable: true,
        }}
      />,
    );
    expect(screen.getByTestId("reflib-reading-structure")).toHaveTextContent(
      "Its pages: no structure found",
    );
    expect(screen.getByTestId("reflib-reading-refused")).toHaveTextContent(
      "The model's profile was not used: no line is set as its heading level 1",
    );
  });

  it("a steward's correction is sent as the profile and its result reported", async () => {
    const corrected: LibraryReading = {
      ...BY_MODEL,
      profile: { source: "steward", by: "alice", profile: BY_MODEL.profile!.profile },
    };
    api.correctReadingProfile.mockResolvedValue({ reading: corrected });
    const onCorrected = vi.fn();
    render(
      <CorrectReadingProfile
        documentId={7}
        mediaType="application/pdf"
        reading={BY_MODEL}
        onCorrected={onCorrected}
      />,
    );

    fireEvent.click(screen.getByTestId("reflib-reading-correct"));
    expect(await screen.findByTestId("reflib-reading-level-2-numbered")).toHaveValue("1.2");
    fireEvent.click(screen.getByTestId("reflib-reading-level-2-remove"));
    fireEvent.change(screen.getByTestId("reflib-reading-index-first"), {
      target: { value: "9" },
    });
    fireEvent.change(screen.getByTestId("reflib-reading-index-last"), {
      target: { value: "10" },
    });
    fireEvent.click(screen.getByTestId("reflib-reading-save"));

    await waitFor(() => expect(api.correctReadingProfile).toHaveBeenCalledTimes(1));
    expect(api.correctReadingProfile).toHaveBeenCalledWith(7, {
      contents: { first_page: 1, last_page: 2 },
      index: { first_page: 9, last_page: 10 },
      levels: [{ size: 14, bold: true, caps: true }],
    });
    await waitFor(() => expect(onCorrected).toHaveBeenCalledWith(corrected));
  });

  it("a refused correction says why and stays open", async () => {
    api.correctReadingProfile.mockRejectedValue(
      new Error("the profile does not fit the document: its index runs to page 40"),
    );
    render(
      <CorrectReadingProfile
        documentId={7}
        mediaType="application/pdf"
        reading={BY_MODEL}
        onCorrected={vi.fn()}
      />,
    );
    fireEvent.click(screen.getByTestId("reflib-reading-correct"));
    fireEvent.click(await screen.findByTestId("reflib-reading-save"));
    expect(await screen.findByText(/its index runs to page 40/)).toBeInTheDocument();
    expect(screen.getByTestId("reflib-reading-dialog")).toBeInTheDocument();
  });
});

const TEXT_PROFILE: ReadingProfile = {
  contents: { first_line: 2, last_line: 7 },
  index: { first_line: 90, last_line: 99 },
  levels: [
    { caps: true, underline: "=", alone: true },
    { numbered: "1.2", lead: false, alone: false },
    { words: 4 },
  ],
};

const TEXT_BY_MODEL: LibraryReading = {
  structure: "profile",
  profile: {
    source: "model",
    model: "anthropic:claude-haiku",
    refused: null,
    profile: TEXT_PROFILE,
  },
  correctable: true,
};

describe("a plain-text document's reading", () => {
  beforeEach(() => {
    api.correctReadingProfile.mockReset();
    api.correctReadingProfile.mockResolvedValue({ reading: TEXT_BY_MODEL });
  });

  const open = async (reading: LibraryReading, mediaType = "text/plain") => {
    render(
      <CorrectReadingProfile
        documentId={7}
        mediaType={mediaType}
        reading={reading}
        onCorrected={vi.fn()}
      />,
    );
    fireEvent.click(screen.getByTestId("reflib-reading-correct"));
    await screen.findByTestId("reflib-reading-save");
  };
  const choose = async (testId: string, name: string) => {
    const input = screen.getByTestId(testId);
    fireEvent.click(input);
    await waitFor(() => expect(input).toHaveAttribute("aria-controls"));
    const list = document.getElementById(input.getAttribute("aria-controls")!)!;
    fireEvent.click(await within(list).findByRole("option", { name, hidden: true }));
  };
  const saved = async () => {
    fireEvent.click(screen.getByTestId("reflib-reading-save"));
    await waitFor(() => expect(api.correctReadingProfile).toHaveBeenCalledTimes(1));
    return api.correctReadingProfile.mock.calls[0][1];
  };

  it("says its lines and the cues of each heading level", () => {
    render(<ReadingSummary reading={TEXT_BY_MODEL} />);
    const profile = screen.getByTestId("reflib-reading-profile");
    expect(profile).toHaveTextContent("Table of contents: lines 2 to 7");
    expect(profile).toHaveTextContent("Index: lines 90 to 99");
    expect(profile).toHaveTextContent(
      "Level 1: all capitals, standing alone, underlined with a row of =",
    );
    expect(profile).toHaveTextContent(
      "Level 2: not standing alone, no colon over an indented block, numbered like 1.2",
    );
    expect(profile).toHaveTextContent("Level 3: word count up to 4");
  });

  it("is saved unchanged as it was", async () => {
    await open(TEXT_BY_MODEL);
    expect(await saved()).toEqual(TEXT_PROFILE);
  });

  it("is saved with its lines and cues changed", async () => {
    await open(TEXT_BY_MODEL);
    fireEvent.change(screen.getByTestId("reflib-reading-contents-last"), {
      target: { value: "8" },
    });
    fireEvent.change(screen.getByTestId("reflib-reading-level-3-words"), {
      target: { value: "6" },
    });
    await choose("reflib-reading-level-1-underline", "Row of -");
    await choose("reflib-reading-level-2-lead", "Yes");
    expect(await saved()).toEqual({
      contents: { first_line: 2, last_line: 8 },
      index: { first_line: 90, last_line: 99 },
      levels: [
        { caps: true, underline: "-", alone: true },
        { numbered: "1.2", lead: true, alone: false },
        { words: 6 },
      ],
    });
  });

  it("with no profile yet is given one by line and by its cues", async () => {
    await open({ structure: "position", profile: null, correctable: true });
    expect(screen.getByLabelText("Contents: first line")).toBeInTheDocument();
    fireEvent.change(screen.getByTestId("reflib-reading-contents-first"), {
      target: { value: "3" },
    });
    fireEvent.click(screen.getByTestId("reflib-reading-add-level"));
    fireEvent.change(await screen.findByTestId("reflib-reading-level-1-words"), {
      target: { value: "5" },
    });
    for (const pdfs of ["size", "bold", "italic", "font"])
      expect(screen.queryByTestId(`reflib-reading-level-1-${pdfs}`)).toBeNull();
    expect(await saved()).toEqual({
      contents: { first_line: 3, last_line: 3 },
      index: null,
      levels: [{ words: 5 }],
    });
  });

  it("a PDF's is saved unchanged as it was, by page and with a PDF's styles alone", async () => {
    await open(BY_MODEL, "application/pdf");
    for (const cue of ["underline", "alone", "lead", "words"])
      expect(screen.queryByTestId(`reflib-reading-level-1-${cue}`)).toBeNull();
    expect(await saved()).toEqual(BY_MODEL.profile!.profile);
  });
});
