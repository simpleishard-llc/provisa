// Copyright (c) 2026 Kenneth Stott
// Canary: dffb8002-22f3-460c-ab22-232e4a40216d
//
// This source code is licensed under the Business Source License 1.1

// REQ-1996: a Logs source is in the source pick list under File; its form names the files and
// their format, a pattern when the format is the source's own, and shows what the files hold
// before the source is saved.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useState } from "react";
import {
  fireEvent,
  render,
  renderInForm,
  screen,
  waitFor,
  within,
} from "../../../test-utils/render";
import { FormRead } from "../../../components/form/FormLayout";
import { LogsFields } from "../LogsFields";
import { SOURCE_TYPES } from "../constants";
import { logsFieldsFromMapping, logsMapping, logsMissing, type LogFieldsOf } from "../logs";
import { seedSource } from "../sourceSeed";
import type { Source } from "../../../types/admin";

const FORMATS = [
  { name: "rfc3164", label: "BSD syslog (RFC 3164)", group: "core", pattern: false },
  { name: "jsonl", label: "JSON lines", group: "core", pattern: false },
  { name: "postgresql_stderr", group: "databases", pattern: false },
  { name: "postgresql_csvlog", group: "databases", pattern: false },
  { name: "regex", label: "Regular expression", group: "custom", pattern: true },
];

const PRESETS = [
  {
    name: "postgresql",
    formats: ["postgresql_stderr", "postgresql_csvlog"],
    source_type: "postgresql",
    files: true,
    credential: [],
  },
  {
    name: "snowflake",
    formats: [],
    source_type: "snowflake",
    files: false,
    credential: ["warehouse", "role"],
  },
];
const CATALOG = { formats: FORMATS, presets: PRESETS };

const REGISTERED = [
  { id: "orders-pg", type: "postgresql" },
  { id: "warehouse", type: "snowflake" },
  { id: "tickets", type: "mysql" },
  { id: "provisa-admin", type: "postgresql", isSystem: true },
];
let sources: object[];
vi.mock("../../../hooks/useAdminQueries", async (original) => ({
  ...(await original<object>()),
  useSources: () => ({ sources }),
}));

const onOpenHolder = vi.fn();
const onNewSource = vi.fn();
beforeEach(() => {
  sources = REGISTERED;
  onOpenHolder.mockReset();
  onNewSource.mockReset();
});

const PREVIEW = {
  files: [{ path: "/var/log/system.log", bytes: 120, modified: "2026-10-12T12:00:00+00:00" }],
  columns: [
    { name: "_file_id", type: "text" },
    { name: "_line_offset", type: "bigint" },
    { name: "_parse_error", type: "text" },
    { name: "process", type: "text" },
    { name: "message", type: "text" },
    { name: "_landed_at", type: "timestamp" },
  ],
  rows: [
    {
      _file_id: "a1",
      _line_offset: 0,
      process: "syslogd",
      message: "ASL Sender Statistics",
      _parse_error: null,
    },
    {
      _file_id: "a1",
      _line_offset: 60,
      process: null,
      message: null,
      _parse_error: "not in the BSD syslog (RFC 3164) form",
    },
  ],
};

function answer(body: unknown, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(body), { status }));
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("the source pick list", () => {
  it("offers log files under File", () => {
    expect(SOURCE_TYPES.find((s) => s.value === "logs")).toMatchObject({
      label: "Log files",
      category: "File",
    });
  });
});

describe("logs helpers", () => {
  it("asks for the files, the format, and a pattern for a format of the source's own", () => {
    expect(logsMissing({})).toEqual(["logs_glob", "logs_format"]);
    expect(logsMissing({ logs_glob: "/var/log/x", logs_format: "regex" })).toEqual([
      "logs_pattern",
    ]);
    expect(logsMissing({ logs_glob: "/var/log/x", logs_format: "jsonl" })).toEqual([]);
  });

  it("saves a pattern only with the regular-expression format and reads the mapping back", () => {
    expect(
      logsMapping({ logs_glob: " /var/log/x ", logs_format: "jsonl", logs_pattern: "(?P<a>.)" }),
    ).toEqual({ glob: "/var/log/x", format: "jsonl" });
    const mapping = logsMapping({
      logs_glob: "/var/log/app.log",
      logs_format: "regex",
      logs_pattern: "(?P<level>\\w+) (?P<message>.*)",
      logs_record_start: "",
    });
    expect(mapping).toEqual({
      glob: "/var/log/app.log",
      format: "regex",
      pattern: "(?P<level>\\w+) (?P<message>.*)",
    });
    expect(logsFieldsFromMapping(JSON.stringify(mapping))).toEqual({
      logs_glob: "/var/log/app.log",
      logs_format: "regex",
      logs_pattern: "(?P<level>\\w+) (?P<message>.*)",
      logs_record_start: "",
    });
  });
});

describe("a saved Logs source", () => {
  it("opens its form with the files and format its mapping holds", () => {
    const mapping = { glob: "/var/log/system.log*", format: "rfc3164" };
    const source = {
      id: "syslog",
      type: "logs",
      mappingJson: JSON.stringify(mapping),
    } as unknown as Source;
    expect(seedSource(source, null).authFields).toMatchObject({
      logs_glob: "/var/log/system.log*",
      logs_format: "rfc3164",
    });
  });
});

describe("LogsFields", () => {
  it("asks for a pattern only for a format of the source's own", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(() => answer(CATALOG)),
    );
    const { rerender } = renderInForm(
      <LogsFields
        fields={{ logs_format: "jsonl" }}
        setFields={vi.fn()}
        {...{ onOpenHolder, onNewSource }}
      />,
    );
    expect(screen.getByTestId("logs-glob")).toBeInTheDocument();
    expect(screen.queryByTestId("logs-pattern")).not.toBeInTheDocument();
    rerender(
      <LogsFields
        fields={{ logs_format: "regex" }}
        setFields={vi.fn()}
        {...{ onOpenHolder, onNewSource }}
      />,
    );
    expect(screen.getByTestId("logs-pattern")).toBeInTheDocument();
    expect(screen.getByTestId("logs-record-start")).toBeInTheDocument();
  });

  it("shows the files, the format's columns and the first rows, a parse error among them", async () => {
    const fetchMock = vi.fn((url: string) =>
      url.endsWith("/formats") ? answer(CATALOG) : answer(PREVIEW),
    );
    vi.stubGlobal("fetch", fetchMock);
    renderInForm(
      <LogsFields
        {...{ onOpenHolder, onNewSource }}
        fields={{ logs_glob: "/var/log/system.log*", logs_format: "rfc3164" }}
        setFields={vi.fn()}
      />,
    );
    fireEvent.click(screen.getByTestId("logs-preview"));
    const result = await screen.findByTestId("logs-preview-result");
    expect(result).toHaveTextContent("/var/log/system.log");
    expect(result).toHaveTextContent("process text, message text");
    expect(result).not.toHaveTextContent("_file_id text");
    expect(screen.getByTestId("logs-preview-rows")).toHaveTextContent("ASL Sender Statistics");
    expect(screen.getByTestId("logs-preview-rows")).toHaveTextContent("not in the BSD syslog");
    const [, init] = fetchMock.mock.calls.find(([url]) => url.endsWith("/preview")) as unknown as [
      string,
      RequestInit,
    ];
    expect(JSON.parse(init.body as string)).toEqual({
      mapping: { glob: "/var/log/system.log*", format: "rfc3164" },
    });
  });

  it("says why the files may not be read", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn((url: string) =>
        url.endsWith("/formats")
          ? answer(CATALOG)
          : answer(
              {
                detail:
                  "/etc/*.log resolves to /etc, outside the directories log files may be read from: /var/log",
                code: "logs.path_refused",
                params: { reason: "/etc/*.log resolves to /etc" },
              },
              403,
            ),
      ),
    );
    renderInForm(
      <LogsFields
        {...{ onOpenHolder, onNewSource }}
        fields={{ logs_glob: "/etc/*.log", logs_format: "rfc3164" }}
        setFields={vi.fn()}
      />,
    );
    fireEvent.click(screen.getByTestId("logs-preview"));
    await waitFor(() =>
      expect(screen.getByTestId("logs-preview-error")).toHaveTextContent(
        "/etc/*.log resolves to /etc",
      ),
    );
  });

  it("cannot preview before the files and their format are named", () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(() => answer(CATALOG)),
    );
    renderInForm(
      <LogsFields
        fields={{ logs_glob: "/var/log/x" }}
        setFields={vi.fn()}
        {...{ onOpenHolder, onNewSource }}
      />,
    );
    expect(screen.getByTestId("logs-preview")).toBeDisabled();
  });
});

describe("a Logs source's one log (REQ-2451)", () => {
  const BILLING = {
    preset: "postgresql",
    glob: "/var/log/postgresql/*.log",
    describes: "billing",
    line_prefix: "%m [%p] %u@%d ",
  };

  let saved: LogFieldsOf;
  function Form({ mapping }: { mapping: object }) {
    const [fields, setFields] = useState(logsFieldsFromMapping(JSON.stringify(mapping)));
    saved = fields;
    return <LogsFields fields={fields} setFields={setFields} {...{ onOpenHolder, onNewSource }} />;
  }
  const open = async (mapping: object) => {
    vi.stubGlobal(
      "fetch",
      vi.fn(() => answer(CATALOG)),
    );
    renderInForm(<Form mapping={mapping} />);
    await waitFor(() => expect(screen.queryByPlaceholderText("Loading formats…")).toBeNull());
  };
  const chooseFormat = async (name: string) => {
    fireEvent.click(screen.getByTestId("logs-format"));
    fireEvent.click(await screen.findByRole("option", { name, hidden: true }));
  };
  const linksOf = (testId: string) =>
    within(screen.getByTestId(testId))
      .queryAllByRole("link")
      .map((a) => [a.textContent, a.getAttribute("href")]);

  it("is saved as it was opened, with what the form has no field for", () => {
    for (const mapping of [
      BILLING,
      { glob: "/var/log/x", format: "jsonl" },
      { glob: "/var/log/x", format: "jsonl", kind: "usage", mapping: { x: "y" } },
    ])
      expect(logsMapping(logsFieldsFromMapping(JSON.stringify(mapping)))).toEqual(mapping);
  });

  it("asks for the files and their format, and for no database", async () => {
    await open({ glob: "/var/log/x", format: "postgresql_stderr" });
    for (const gone of ["add", "name", "via", "preset", "describes", "line-prefix"])
      expect(screen.queryByTestId(`logs-${gone}`)).not.toBeInTheDocument();
    expect(screen.getByTestId("logs-format")).toHaveValue("PostgreSQL log (stderr)");
  });

  it("says what a log source is for, and links to each source that can read its own log", async () => {
    await open({ glob: "/var/log/x", format: "jsonl" });
    expect(screen.getByTestId("logs-held-note")).toHaveTextContent(
      "A log source is mainly for a log that belongs to no registered source. A registered source can reach its own log once that is configured on it. orders-pg, warehouse",
    );
    expect(linksOf("logs-held-note")).toEqual([
      ["orders-pg", "/sources?expanded=orders-pg&section=settings"],
      ["warehouse", "/sources?expanded=warehouse&section=settings"],
    ]);
    fireEvent.click(screen.getByRole("link", { name: "warehouse" }));
    expect(onOpenHolder).toHaveBeenCalledExactlyOnceWith("warehouse");
  });

  it("has no link where no registered source can read its own log", async () => {
    sources = REGISTERED.slice(2);
    await open({ glob: "/var/log/x", format: "jsonl" });
    expect(screen.getByTestId("logs-held-note")).toHaveTextContent(/configured on it\.$/);
    expect(linksOf("logs-held-note")).toEqual([]);
  });

  it("points a PostgreSQL format to the source of its database, and still saves it", async () => {
    await open({ glob: "/var/log/pg/*.csv", format: "jsonl" });
    expect(screen.queryByTestId("logs-database-note")).not.toBeInTheDocument();
    await chooseFormat("PostgreSQL csvlog");
    expect(screen.getByTestId("logs-database-note")).toHaveTextContent(
      "This is the log of a database. Saved here, it is a plain table of its records. It is switched on at the source of that database: orders-pg, New PostgreSQL source",
    );
    // A Snowflake source holds no PostgreSQL log.
    expect(linksOf("logs-database-note")).toEqual([
      ["orders-pg", "/sources?expanded=orders-pg&section=settings"],
      ["New PostgreSQL source", "/sources?new=postgresql"],
    ]);
    fireEvent.click(screen.getByRole("link", { name: "New PostgreSQL source" }));
    expect(onNewSource).toHaveBeenCalledExactlyOnceWith("postgresql");
    fireEvent.click(
      within(screen.getByTestId("logs-database-note")).getByRole("link", { name: "orders-pg" }),
    );
    expect(onOpenHolder).toHaveBeenCalledExactlyOnceWith("orders-pg");
    expect(screen.getByTestId("logs-preview")).toBeEnabled();
    expect(logsMapping(saved)).toEqual({ glob: "/var/log/pg/*.csv", format: "postgresql_csvlog" });
  });

  it("offers a new PostgreSQL source alone where none is registered", async () => {
    sources = REGISTERED.slice(1);
    await open({ glob: "/var/log/pg/*.log", format: "postgresql_stderr" });
    expect(linksOf("logs-database-note")).toEqual([
      ["New PostgreSQL source", "/sources?new=postgresql"],
    ]);
  });

  it("shows what a log kept with a preset is, and saves it unchanged", async () => {
    await open(BILLING);
    const what = screen.getByTestId("logs-kept");
    expect(what).toHaveTextContent("PostgreSQL statement log");
    expect(screen.getByTestId("logs-kept-describes")).toHaveTextContent("billing");
    expect(screen.getByTestId("logs-kept-line-prefix")).toHaveTextContent("%m [%p] %u@%d");
    expect(screen.queryByRole("textbox", { name: /Describes|Line prefix/ })).toBeNull();
    expect(screen.queryByTestId("logs-database-note")).not.toBeInTheDocument();
    expect(screen.getByTestId("logs-preview")).toBeEnabled();
    expect(logsMapping(saved)).toEqual(BILLING);
  });

  it("shows it where the source is read", () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(() => answer(CATALOG)),
    );
    render(
      <FormRead testId="read">
        <Form mapping={BILLING} />
      </FormRead>,
    );
    const row = screen.getByText("PostgreSQL statement log").closest(".form-field");
    expect(row?.parentElement).toBe(screen.getByTestId("read"));
    expect(screen.getByText("billing").closest(".form-field")?.parentElement).toBe(
      screen.getByTestId("read"),
    );
  });

  it("drops a line prefix with the plain format it belongs to", async () => {
    await open(BILLING);
    await chooseFormat("PostgreSQL csvlog");
    const { line_prefix: _dropped, ...rest } = BILLING;
    expect(logsMapping(saved)).toEqual({ ...rest, format: "postgresql_csvlog" });
  });

  it("shows no log what another's preview found", async () => {
    await open(BILLING);
    vi.stubGlobal(
      "fetch",
      vi.fn(() => answer(PREVIEW)),
    );
    fireEvent.click(screen.getByTestId("logs-preview"));
    await screen.findByTestId("logs-preview-result");
    fireEvent.change(screen.getByTestId("logs-glob"), { target: { value: "/var/log/other" } });
    expect(screen.queryByTestId("logs-preview-result")).not.toBeInTheDocument();
  });
});
