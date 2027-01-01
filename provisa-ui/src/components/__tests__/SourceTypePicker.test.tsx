// Copyright (c) 2026 Kenneth Stott
// Canary: 1255c862-e4a9-44d6-a9d1-bfc14dbca639
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1938: the source-type picker lists the form's grouped types, filters in place, and picks.
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent } from "../../test-utils/render";
import { SourceTypePicker, type PickerGroup } from "../SourceTypePicker";
import { storageKey as scopedKey } from "../../lib/browserStorage";

const GROUPS: PickerGroup[] = [
  {
    group: "RDBMS",
    items: [
      {
        value: "postgresql",
        label: "PostgreSQL · LIVE",
        name: "PostgreSQL",
        reach: { tag: "live", liveEngines: [] },
      },
      { value: "sqlserver", label: "SQL Server" },
      { value: "oracle", label: "Oracle (needs Trino)", disabled: true },
    ],
  },
  { group: "Streaming", items: [{ value: "kafka", label: "Kafka" }] },
];

function open(onPick = vi.fn(), onClose = vi.fn()) {
  render(
    <SourceTypePicker
      opened
      onClose={onClose}
      groups={GROUPS}
      value="postgresql"
      onPick={onPick}
    />,
  );
  return { onPick, onClose };
}

describe("SourceTypePicker", () => {
  beforeEach(() => window.localStorage.clear());

  it("shows a connector's own icon and description, and finds it by the description", async () => {
    const icon = "data:image/png;base64,AAAA";
    render(
      <SourceTypePicker
        opened
        onClose={vi.fn()}
        groups={[
          {
            group: "Connectors",
            items: [
              { value: "connector:crm", label: "crm", icon, description: "Accounts and contacts" },
              { value: "connector:hr", label: "hr" },
            ],
          },
        ]}
        value=""
        onPick={vi.fn()}
      />,
    );
    const image = await screen.findByTestId("source-icon-connector:crm");
    expect(image).toHaveAttribute("src", icon);
    expect(screen.getByTestId("source-description-connector:crm")).toHaveTextContent(
      "Accounts and contacts",
    );
    expect(screen.queryByTestId("source-icon-connector:hr")).toBeNull();
    fireEvent.change(screen.getByTestId("source-type-picker-search"), {
      target: { value: "contacts" },
    });
    expect(screen.getByTestId("source-type-option-connector:crm")).toBeInTheDocument();
    expect(screen.queryByTestId("source-type-option-connector:hr")).toBeNull();
  });

  it("lists every type under its category, with a logo or a lettered tile", async () => {
    open();
    expect(await screen.findByTestId("source-type-picker-section-RDBMS")).toBeInTheDocument();
    expect(screen.getByTestId("source-type-picker-section-Streaming")).toBeInTheDocument();
    expect(screen.getByTestId("source-logo-postgresql").tagName.toLowerCase()).toBe("svg");
    expect(screen.getByTestId("source-logo-sqlserver").textContent).toBe("SS");
  });

  it("scrolls the list alone, with the search box, the chips and the legend pinned above it", async () => {
    open();
    const list = await screen.findByTestId("source-type-picker-body");
    // The dialog's own content does not scroll as a whole.
    expect(list.closest("[data-modal-scroll]")).toHaveClass("modal-layout__scroll--fill");
    expect(list).toHaveStyle({ overflowY: "auto", minHeight: "0" });
    expect(list).toContainElement(screen.getByTestId("source-type-option-kafka"));
    for (const pinned of ["search", "cat-all", "cat-Streaming", "legend"])
      expect(list).not.toContainElement(screen.getByTestId(`source-type-picker-${pinned}`));
  });

  it("filters by name and by alias", async () => {
    open();
    fireEvent.change(await screen.findByTestId("source-type-picker-search"), {
      target: { value: "mssql" },
    });
    expect(screen.getByTestId("source-type-option-sqlserver")).toBeInTheDocument();
    expect(screen.queryByTestId("source-type-option-postgresql")).toBeNull();
    expect(screen.queryByTestId("source-type-picker-section-Streaming")).toBeNull();
  });

  // REQ-1923: a person looking for their mail types "gmail", not the suite's name.
  it.each(["gmail", "mail", "email", "google", "google mail", "calendar", "tasks", "workspace"])(
    "finds Google Workspace by %s",
    async (typed) => {
      render(
        <SourceTypePicker
          opened
          onClose={vi.fn()}
          groups={[
            ...GROUPS,
            {
              group: "Enterprise",
              items: [{ value: "google_workspace", label: "Google Workspace (Gmail)" }],
            },
          ]}
          value="postgresql"
          onPick={vi.fn()}
        />,
      );
      fireEvent.change(await screen.findByTestId("source-type-picker-search"), {
        target: { value: typed },
      });
      expect(screen.getByTestId("source-type-option-google_workspace")).toBeInTheDocument();
      expect(screen.queryByTestId("source-type-option-kafka")).toBeNull();
    },
  );

  // REQ-1923: likewise Microsoft 365, by what its mail is called.
  it.each([
    "exchange",
    "outlook",
    "office 365",
    "o365",
    "microsoft mail",
    "mail",
    "email",
    "calendar",
    "tasks",
    "to do",
    "microsoft 365",
  ])("finds Microsoft 365 by %s", async (typed) => {
    render(
      <SourceTypePicker
        opened
        onClose={vi.fn()}
        groups={[
          ...GROUPS,
          {
            group: "Enterprise",
            items: [{ value: "microsoft_365", label: "Microsoft 365 (Outlook, Exchange)" }],
          },
        ]}
        value="postgresql"
        onPick={vi.fn()}
      />,
    );
    fireEvent.change(await screen.findByTestId("source-type-picker-search"), {
      target: { value: typed },
    });
    expect(screen.getByTestId("source-type-option-microsoft_365")).toBeInTheDocument();
    expect(screen.queryByTestId("source-type-option-kafka")).toBeNull();
  });

  it("says so when nothing matches", async () => {
    open();
    fireEvent.change(await screen.findByTestId("source-type-picker-search"), {
      target: { value: "zzz-nothing" },
    });
    expect(screen.getByTestId("source-type-picker-empty")).toBeInTheDocument();
  });

  describe("the Code Resolvers group", () => {
    const CODE: PickerGroup[] = [
      ...GROUPS,
      {
        group: "Code",
        items: [
          { value: "node", label: "Node.js" },
          { value: "python", label: "Python" },
        ],
      },
    ];
    const openCode = () =>
      render(<SourceTypePicker opened onClose={vi.fn()} groups={CODE} value="" onPick={vi.fn()} />);

    it("is headed Code Resolvers, saying what is in it, on its chip and its section", async () => {
      openCode();
      const section = await screen.findByTestId("source-type-picker-section-Code");
      expect(section).toHaveTextContent("Code Resolvers");
      expect(section).toHaveTextContent("Business logic in Python or Node");
      // The chip's test id is on its input; the label beside it is what shows.
      expect(screen.getByText("Code Resolvers (2)")).toBeInTheDocument();
      // Only this group carries a line under its heading.
      expect(screen.getByTestId("source-type-picker-section-RDBMS")).not.toHaveTextContent(
        "Business logic",
      );
    });

    it.each(["code", "resolver", "code resolver", "python", "node"])(
      "finds both code types, or the one named, by %s",
      async (query) => {
        openCode();
        fireEvent.change(await screen.findByTestId("source-type-picker-search"), {
          target: { value: query },
        });
        const shown = ["node", "python"].filter(
          (v) => screen.queryByTestId(`source-type-option-${v}`) !== null,
        );
        expect(shown).toEqual(
          query === "python" ? ["python"] : query === "node" ? ["node"] : ["node", "python"],
        );
        expect(screen.queryByTestId("source-type-option-postgresql")).toBeNull();
      },
    );
  });

  describe("layout", () => {
    // The groups flow in CSS columns: the count follows the dialog's width and the heights
    // balance, a group never splits across columns, and the order runs down, then across.
    it("flows the groups in columns about 210px wide, each group whole, in order", async () => {
      open();
      const columns = await screen.findByTestId("source-type-picker-columns");
      expect(columns.style.columnWidth).toBe("210px");
      expect(columns.style.gridTemplateColumns).toBe("");
      const sections = Array.from(
        columns.querySelectorAll<HTMLElement>('[data-testid^="source-type-picker-section-"]'),
      );
      expect(sections.map((s) => s.dataset.testid)).toEqual([
        "source-type-picker-section-RDBMS",
        "source-type-picker-section-Streaming",
      ]);
      for (const s of sections) {
        expect(s.parentElement).toBe(columns);
        expect(s.style.breakInside).toBe("avoid");
      }
    });

    it("wraps a long name to two lines instead of truncating it", async () => {
      open();
      const name = await screen.findByTestId("source-name-postgresql");
      expect(name).toHaveTextContent("PostgreSQL");
      expect(name).not.toHaveAttribute("data-truncate");
      expect(name).toHaveAttribute("data-line-clamp");
      expect(name.style.getPropertyValue("--text-line-clamp")).toBe("2");
    });
  });

  it("counts on the All chip every type All lists, as the category chips count theirs", async () => {
    render(
      <SourceTypePicker
        opened
        onClose={vi.fn()}
        // Kafka stands in two categories, so All lists it twice.
        groups={[...GROUPS, { group: "NoSQL", items: [{ value: "kafka", label: "Kafka" }] }]}
        value=""
        onPick={vi.fn()}
      />,
    );
    const list = await screen.findByTestId("source-type-picker-body");
    expect(list.querySelectorAll("[data-picker-row]")).toHaveLength(5);
    // The chip's test id is on its input; the label beside it is what shows.
    expect(screen.getByText("All (5)")).toBeInTheDocument();
    expect(screen.getByText("Streaming (1)")).toBeInTheDocument();
    // A search or a chosen category changes neither count.
    fireEvent.change(screen.getByTestId("source-type-picker-search"), {
      target: { value: "mssql" },
    });
    fireEvent.click(screen.getByTestId("source-type-picker-cat-Streaming"));
    expect(screen.getByText("All (5)")).toBeInTheDocument();
    expect(screen.getByText("Streaming (1)")).toBeInTheDocument();
  });

  it("a category chip shows only that category", async () => {
    open();
    fireEvent.click(await screen.findByTestId("source-type-picker-cat-Streaming"));
    expect(screen.getByTestId("source-type-option-kafka")).toBeInTheDocument();
    expect(screen.queryByTestId("source-type-option-postgresql")).toBeNull();
  });

  it("picking a type reports it, closes, and remembers it as recent", async () => {
    const { onPick, onClose } = open();
    fireEvent.click(await screen.findByTestId("source-type-option-kafka"));
    expect(onPick).toHaveBeenCalledWith("kafka");
    expect(onClose).toHaveBeenCalled();
    expect(
      JSON.parse(window.localStorage.getItem(scopedKey("provisa.sourceTypePicker.recent"))!),
    ).toEqual(["kafka"]);
  });

  it("a type the engine cannot reach is shown but cannot be picked", async () => {
    const { onPick } = open();
    const oracle = await screen.findByTestId("source-type-option-oracle");
    expect(oracle).toBeDisabled();
    fireEvent.click(oracle);
    expect(onPick).not.toHaveBeenCalled();
  });

  it("shows reach as an icon with its text as the accessible name, not the label suffix", async () => {
    open();
    const pg = await screen.findByTestId("source-type-option-postgresql");
    expect(pg.textContent).toContain("PostgreSQL");
    expect(pg.textContent).not.toContain("LIVE");
    expect(screen.getByTestId("source-reach-live")).toHaveAttribute("aria-label");
    expect(screen.getByTestId("source-type-picker-legend")).toBeInTheDocument();
    expect(screen.queryByTestId("source-type-picker-legend-liveDev")).toBeNull();
  });

  it("marks a code type live in dev mode alone, saying built sources are copied", async () => {
    // REQ-2267: an engine that attaches dev-mode sidecars alone (ClickHouse) lands built sources.
    render(
      <SourceTypePicker
        opened
        onClose={vi.fn()}
        groups={[
          {
            group: "Code",
            items: [
              {
                value: "python",
                label: "Python · LIVE in dev mode",
                name: "Python",
                reach: { tag: "liveDev", liveEngines: ["DuckDB"] },
              },
            ],
          },
        ]}
        value=""
        onPick={vi.fn()}
      />,
    );
    const py = await screen.findByTestId("source-type-option-python");
    expect(py).not.toBeDisabled();
    expect(py.textContent).not.toContain("LIVE");
    expect(screen.getByTestId("source-reach-liveDev")).toHaveAttribute(
      "aria-label",
      "Live in dev mode; built sources are copied",
    );
    expect(screen.getByTestId("source-type-picker-legend-liveDev")).toBeInTheDocument();
  });

  it("names the identity directory a built source needs when the engine is gated by it", async () => {
    render(
      <SourceTypePicker
        opened
        onClose={vi.fn()}
        groups={[
          {
            group: "Code",
            items: [
              {
                value: "python",
                label: "Python · LIVE in dev mode",
                name: "Python",
                reach: { tag: "liveDevIdentity", liveEngines: ["DuckDB"] },
              },
            ],
          },
        ]}
        value=""
        onPick={vi.fn()}
      />,
    );
    const py = await screen.findByTestId("source-type-option-python");
    expect(py).not.toBeDisabled();
    expect(screen.getByTestId("source-reach-liveDevIdentity")).toHaveAttribute(
      "aria-label",
      "Live in dev mode; built sources need the engine identity directory",
    );
    expect(screen.getByTestId("source-type-picker-legend-liveDevIdentity")).toBeInTheDocument();
  });

  // REQ-2492: each type shows its reach as LIVE, PUSH or PULL, each with its legend entry.
  it("shows a pushed type as PUSH and a copied type as PULL, each in the legend", async () => {
    render(
      <SourceTypePicker
        opened
        onClose={vi.fn()}
        groups={[
          {
            group: "Streaming",
            items: [
              {
                value: "kafka",
                label: "Kafka · PUSH",
                name: "Kafka",
                reach: { tag: "push", liveEngines: [] },
              },
            ],
          },
          {
            group: "RDBMS",
            items: [
              {
                value: "oracle",
                label: "Oracle · PULL",
                name: "Oracle",
                reach: { tag: "pull", liveEngines: ["Trino"] },
              },
            ],
          },
        ]}
        value=""
        onPick={vi.fn()}
      />,
    );
    const kafka = await screen.findByTestId("source-type-option-kafka");
    expect(kafka).not.toBeDisabled();
    expect(kafka.textContent).not.toContain("PUSH");
    expect(screen.getByTestId("source-reach-push")).toHaveAttribute(
      "aria-label",
      "Push (written by its own process)",
    );
    expect(screen.getByTestId("source-reach-pull")).toHaveAttribute(
      "aria-label",
      "Pull (a copy Provisa refreshes)",
    );
    const legend = screen.getByTestId("source-type-picker-legend");
    expect(legend).toHaveTextContent("Live (read in place, always current)");
    expect(legend).toHaveTextContent("Push (written by its own process)");
    expect(legend).toHaveTextContent("Pull (a copy Provisa refreshes)");
    expect(legend).not.toHaveTextContent("Replica");
  });
});
