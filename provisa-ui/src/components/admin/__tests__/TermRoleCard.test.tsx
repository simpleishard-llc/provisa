// Copyright (c) 2026 SimpleIsHard LLC
// Canary: ae9f3365-daeb-42ab-a5dd-cbccab9c5c73
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2141 (amended 2026-12-07, CLASSES AND PROPERTIES SHOWN): the role in the term list opens a card
// that stays open, is reached by keyboard and holds links: a Property's Classes, or no Class; a
// Class's Properties and related Classes. About twelve, then +N more, which leads to the term's page.

import { beforeEach, describe, expect, it, vi } from "vitest";
import userEvent from "@testing-library/user-event";
import { MantineProvider, Table } from "@mantine/core";
import { fireEvent, render, screen, waitFor, within } from "../../../test-utils/render";
import type { ClassProperties, ListedGlossaryTerm } from "../../../api/glossary";

const api = vi.hoisted(() => ({ read: vi.fn() }));
vi.mock("../../../api/glossary", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/glossary")>()),
  fetchClassProperties: api.read,
}));
const auth = vi.hoisted(() => ({
  capabilities: ["glossary_read", "table_registration", "query_development"],
}));
vi.mock("../../../context/AuthContext", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../context/AuthContext")>()),
  useAuth: () => auth,
}));

import { TermRow } from "../TermRow";

const TERM = {
  id: 7,
  name: "pet",
  definition: "An animal.",
  calculation_method: null,
  is_abstract: false,
  deprecated: false,
  ref_count: 1,
  table_count: 1,
  identity_gap: false,
  related_to: 0,
  findings: 0,
  status: "approved",
  status_reason: null,
  status_by: null,
  retire_on: null,
  export_excluded: false,
  retired: false,
  grounding: "grounded",
  agent_visible: true,
  domains: [],
  grounded_to: null,
  relationships: 0,
} as unknown as ListedGlossaryTerm;
const PROPERTY = { ...TERM, table_count: 0 } as ListedGlossaryTerm;

const term = (id: number, name: string) => ({ term_id: id, name });
const property = (id: number | null, name: string) => ({
  term_id: id,
  name: id === null ? null : name,
  table_id: 3,
  table_name: "pets",
  alias: null,
  domain_id: "pet_store",
  column_name: name,
  column_alias: null,
});
const NONE: ClassProperties = { classes: [], properties: [], refers_to: [], referred_to_by: [] };

const opened = vi.fn();
const draw = (t: ListedGlossaryTerm = TERM) =>
  render(
    // jsdom lays nothing out, so Mantine would hide the card as if its icon were scrolled away.
    <MantineProvider env="test">
      <Table>
        <Table.Tbody>
          <TermRow
            term={t}
            label={t.name}
            namesOnly
            selected={false}
            onClick={opened}
            onClickCapture={() => undefined}
          />
        </Table.Tbody>
      </Table>
    </MantineProvider>,
  );
const icon = () => screen.getByTestId("glossary-role-7");
const card = () => screen.findByTestId("glossary-role-7-card");

beforeEach(() => {
  opened.mockClear();
  api.read.mockReset();
  api.read.mockResolvedValue({
    ...NONE,
    properties: [property(11, "pet color"), property(null, "weight")],
    refers_to: [term(21, "owner")],
    referred_to_by: [term(22, "visit")],
  });
});

describe("a Class's card", () => {
  it("is read and drawn only once it opens", async () => {
    draw();
    expect(api.read).not.toHaveBeenCalled();
    fireEvent.mouseEnter(icon());
    await card();
    expect(api.read).toHaveBeenCalledWith(7);
  });

  it("links its Properties and its related Classes, by direction", async () => {
    draw();
    fireEvent.mouseEnter(icon());
    await card();
    const list = async (id: string) =>
      within(await screen.findByTestId(`glossary-role-7-card-${id}`))
        .getAllByRole("link")
        .map((a) => [a.textContent, a.getAttribute("href")]);
    expect((await list("properties"))[0]).toEqual(["pet color", "/context/ontology?term=11"]);
    expect((await list("properties"))[1][0]).toBe("weight");
    expect((await list("properties"))[1][1]).toContain("column=weight");
    expect(await list("refers-to")).toEqual([["owner", "/context/ontology?term=21"]]);
    expect(await list("referred-to-by")).toEqual([["visit", "/context/ontology?term=22"]]);
    expect(screen.getByTestId("glossary-role-7-card-refers-to")).toHaveTextContent(/^Refers to/);
    expect(screen.getByTestId("glossary-role-7-card-referred-to-by")).toHaveTextContent(
      /^Referred to by/,
    );
  });

  it("stays open while the pointer is on it, and closes once it leaves", async () => {
    draw();
    fireEvent.mouseEnter(icon());
    const open = await card();
    fireEvent.mouseLeave(icon());
    fireEvent.mouseEnter(open);
    await new Promise((r) => setTimeout(r, 400));
    expect(screen.getByTestId("glossary-role-7-card")).toBeInTheDocument();
    fireEvent.mouseLeave(open);
    await waitFor(() => expect(screen.queryByTestId("glossary-role-7-card")).toBeNull());
  });

  it("is reached by keyboard: Enter goes in, Tab reaches its links, Escape gives focus back", async () => {
    const user = userEvent.setup();
    draw();
    await user.tab();
    expect(icon()).toHaveFocus();
    await user.keyboard("{Enter}");
    const open = await card();
    await waitFor(() => expect(open).toHaveFocus());
    const first = await within(open).findByRole("link", { name: "pet color" });
    await user.tab();
    expect(first).toHaveFocus();
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByTestId("glossary-role-7-card")).toBeNull());
    expect(icon()).toHaveFocus();
    expect(opened).not.toHaveBeenCalled();
  });

  it("opens no row when it, or a link in it, is pressed", async () => {
    draw();
    fireEvent.click(icon());
    fireEvent.click(await within(await card()).findByRole("link", { name: "owner" }));
    expect(opened).not.toHaveBeenCalled();
  });

  it("ends a list after twelve with +N more, leading to that section of the term's page", async () => {
    api.read.mockResolvedValue({
      ...NONE,
      properties: Array.from({ length: 15 }, (_, i) => property(100 + i, `p${i}`)),
      refers_to: Array.from({ length: 12 }, (_, i) => term(200 + i, `c${i}`)),
    });
    draw();
    fireEvent.click(icon());
    const more = await screen.findByTestId("glossary-role-7-card-properties-more");
    expect(more).toHaveTextContent("+3 more");
    expect(more).toHaveAttribute("href", "/context/ontology?term=7&section=class-properties");
    expect(
      within(screen.getByTestId("glossary-role-7-card-properties")).getAllByRole("link"),
    ).toHaveLength(13);
    expect(screen.queryByTestId("glossary-role-7-card-refers-to-more")).toBeNull();
  });

  it("says why it could not be read", async () => {
    api.read.mockRejectedValue(new Error("refused"));
    draw();
    fireEvent.click(icon());
    expect(await screen.findByTestId("glossary-role-7-card-error")).toHaveTextContent("refused");
  });
});

describe("a Property's card", () => {
  it("links the Classes it is a Property of", async () => {
    api.read.mockResolvedValue({ ...NONE, classes: [term(31, "pet")] });
    draw(PROPERTY);
    fireEvent.click(icon());
    const list = await screen.findByTestId("glossary-role-7-card-classes");
    expect(within(list).getByRole("link", { name: "pet" })).toHaveAttribute(
      "href",
      "/context/ontology?term=31",
    );
    expect(screen.queryByTestId("glossary-role-7-card-properties")).toBeNull();
  });

  it("says No Class where there is none", async () => {
    api.read.mockResolvedValue(NONE);
    draw(PROPERTY);
    fireEvent.click(icon());
    expect(await screen.findByTestId("glossary-role-7-card-classes")).toHaveTextContent("No Class");
  });
});
