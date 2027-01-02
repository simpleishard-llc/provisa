// Copyright (c) 2026 Kenneth Stott
// Canary: eb92c434-adc4-4c7b-aa21-c21d93fe3ad2
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2145, REQ-2208: a term is tagged from its own page. Its fields are drawn read (a FormRead),
// and the tag's form opened from there is still a form: a reason to type, citations to add and a
// Save. The real TermReadView, TagControl and forms; only the server's answers are stood in for.

import { useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { TextInput } from "@mantine/core";
import { act, fireEvent, render, screen, waitFor, within } from "../test-utils/render";
import { offeredTagsFor } from "../test-utils/offeredTags";
import type { LibraryCitation, Tag, TagAssignment, TagTarget } from "../types/admin";
import type { GlossaryTermDetail } from "../api/glossary";
import type { CitationPlace } from "../hooks/useTagQueries";

const TAG: Tag = {
  id: "pii",
  description: "Personally identifiable",
  appliesTo: ["term"],
  isSystem: true,
  derived: false,
  reasonPolicy: "optional",
  expiresPolicy: "hidden",
  paramPolicy: "none",
  copyToDerived: "never",
  sensitive: false,
  paramValues: [],
  requiresCitation: true,
  required: false,
  allowedDomains: [],
  citations: [],
  needsReview: false,
};

// The server's assignments: what assignTag saves, every reader of them reads again.
const server = vi.hoisted(() => ({
  assignments: [] as unknown[],
  readers: new Set<() => void>(),
}));
const assignTag = vi.fn(async (input: TagAssignment, places?: CitationPlace[]) => {
  const citations: LibraryCitation[] = (places ?? []).map((p) => ({
    ...p,
    documentTitle: "Data Policy",
    documentSource: "policy.md",
    textSha256: "a",
    citedBy: "ann",
    citedAt: "2026-12-24T00:00:00",
    state: "current",
    needsReview: false,
  }));
  server.assignments = [{ ...input, citations }];
  act(() => server.readers.forEach((read) => read()));
  return { success: true, message: "" };
});

vi.mock("../hooks/useTagQueries", async (importOriginal) => {
  const { useEffect, useReducer } = await import("react");
  return {
    ...(await importOriginal<typeof import("../hooks/useTagQueries")>()),
    useTags: () => ({ tags: [TAG], loading: false }),
    useTagAssignments: () => {
      const [, read] = useReducer((n: number) => n + 1, 0);
      useEffect(() => {
        server.readers.add(read);
        return () => void server.readers.delete(read);
      }, []);
      return { tagAssignments: server.assignments as TagAssignment[], refetch: vi.fn() };
    },
    useAssignTag: () => ({ assignTag }),
    useOfferedTags: (target: TagTarget) => offeredTagsFor([TAG], target, new Set()),
  };
});
vi.mock("../api/referenceLibrary", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/referenceLibrary")>()),
  fetchLibrary: vi.fn(async () => [{ id: 3, title: "Data Policy", index_status: "ready" }]),
  fetchLibraryDocument: vi.fn(async () => ({ id: 3, passage_list: [] })),
}));
// A citation is a link into the Library, drawn for the viewer's rights (EntityLink).
vi.mock("../context/AuthContext", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../context/AuthContext")>()),
  useAuth: () => ({ capabilities: [], actingRoles: "analyst" }),
}));
// What the page has beside its fields is tested on its own; jsdom draws no canvas.
vi.mock("../components/graph3d/OntologyGraph", () => ({ OntologySnippet: () => null }));
vi.mock("../components/admin/GlossaryGroundedTables", () => ({
  GlossaryGroundedTables: () => null,
}));
vi.mock("../components/admin/GlossaryRelationships", () => ({ GlossaryRelationships: () => null }));
vi.mock("../components/admin/TermDocuments", () => ({ TermDocuments: () => null }));

import { TermReadView } from "../components/admin/TermReadView";
import { FormField, FormFooter, FormLayout, FormRead } from "../components/form/FormLayout";
import { ModalLayout } from "../components/modal/ModalLayout";

const TERM = {
  id: 4,
  name: "Customer email",
  definition: "Where a customer is written to.",
  domains: ["sales"],
  tags: [],
  status: "approved",
  grounding: "grounded",
  ref_count: 0,
  table_count: 0,
  refs: [],
  command_refs: [],
  experts: [],
  measured_by: [],
  grounding_metrics: [],
  export_excluded: false,
} as unknown as GlossaryTermDetail;

function view(canEdit = true, onTagsChanged = vi.fn()) {
  render(
    <TermReadView
      term={TERM}
      relTypeOptions={[]}
      otherTermOptions={[]}
      relLabel={(_o, r) => r}
      navigateToTerm={vi.fn()}
      canEdit={canEdit}
      onTagsChanged={onTagsChanged}
      onEdgesChanged={vi.fn()}
    />,
  );
  return onTagsChanged;
}

const picker = () => fireEvent.click(screen.getByTestId("tag-picker-toggle"));
const option = () => screen.findByTestId("tag-option-pii");

async function cite(title: string) {
  const input = screen.getByTestId("tag-citations-pii-picker-document");
  fireEvent.click(input);
  await waitFor(() => {
    if (!input.getAttribute("aria-controls")) throw new Error("dropdown not open");
  });
  const listbox = document.getElementById(input.getAttribute("aria-controls") as string);
  fireEvent.click(
    await within(listbox as HTMLElement).findByRole("option", { name: title, hidden: true }),
  );
  fireEvent.click(screen.getByTestId("tag-citations-pii-picker-add"));
}

beforeEach(() => {
  server.assignments = [];
  server.readers.clear();
  assignTag.mockClear();
});

describe("a term tagged from its own page", () => {
  it("takes a reason and a citation, saves them, shows the chip, and reopens with both", async () => {
    const onTagsChanged = view();
    picker();
    fireEvent.click(await option());
    fireEvent.change(screen.getByTestId("tag-reason-pii"), {
      target: { value: "Names a person" },
    });
    await cite("Data Policy");
    await screen.findByTestId("tag-citations-pii-row-3-");
    expect(screen.queryByTestId("tag-pill-pii")).toBeNull();
    fireEvent.click(screen.getByTestId("tag-apply-pii"));

    const chip = await screen.findByTestId("tag-pill-pii");
    expect(assignTag).toHaveBeenCalledTimes(1);
    expect(assignTag.mock.calls[0]).toEqual([
      expect.objectContaining({ tagId: "pii", termId: 4, reason: "Names a person" }),
      [expect.objectContaining({ documentId: 3, sectionHeading: null, sectionPage: null })],
    ]);
    expect(onTagsChanged).toHaveBeenCalledTimes(1);
    expect(await option()).toBeChecked();

    fireEvent.click(chip);
    const form = within(await screen.findByTestId("tag-detail-pii"));
    expect(form.getByTestId("tag-reason-pii")).toHaveValue("Names a person");
    expect(form.getByTestId("tag-citations-pii-row-3-")).toHaveTextContent("Data Policy");
    expect(form.getByTestId("tag-apply-pii")).toBeEnabled();
  });

  it.each([
    ["its button", () => picker()],
    ["a press outside it", () => fireEvent.mouseDown(document.body)],
  ])("does not keep a tick that was not saved when the picker closes by %s", async (_by, close) => {
    view();
    picker();
    fireEvent.click(await option());
    expect(screen.getByTestId("tag-form-pii")).toBeInTheDocument();
    close();
    await waitFor(() => expect(screen.queryByTestId("tag-option-pii")).toBeNull());
    picker();
    expect(await option()).not.toBeChecked();
    expect(screen.queryByTestId("tag-form-pii")).toBeNull();
    expect(assignTag).not.toHaveBeenCalled();
  });

  it("is read, with nothing to change, by a reader who does not curate the glossary", async () => {
    server.assignments = [
      { tagId: "pii", objectType: "term", termId: 4, reason: "Names a person", citations: [] },
    ];
    view(false);
    fireEvent.click(screen.getByTestId("tag-pill-pii"));
    const detail = within(await screen.findByTestId("tag-detail-pii"));
    expect(detail.getByTestId("tag-read-pii")).toHaveTextContent("Names a person");
    expect(detail.queryByRole("textbox")).toBeNull();
    expect(detail.queryByTestId("tag-apply-pii")).toBeNull();
  });
});

describe("a dialog opened from a form drawn read", () => {
  function Dialog() {
    const [name, setName] = useState("");
    return (
      <FormRead>
        <ModalLayout opened onClose={vi.fn()} title="Name it">
          <FormLayout>
            <FormField size="medium">
              <TextInput label="Name" value={name} onChange={(e) => setName(e.target.value)} />
            </FormField>
            <FormFooter onSave={vi.fn()} saveProps={{ "data-testid": "dialog-save" }} />
          </FormLayout>
        </ModalLayout>
      </FormRead>
    );
  }

  it("is a form to fill in and save", async () => {
    render(<Dialog />);
    fireEvent.change(await screen.findByLabelText("Name"), { target: { value: "Ann" } });
    expect(screen.getByLabelText("Name")).toHaveValue("Ann");
    expect(await screen.findByTestId("dialog-save")).toBeEnabled();
  });
});
