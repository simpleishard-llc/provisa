// Copyright (c) 2026 Kenneth Stott
// Canary: dffb8002-22f3-460c-ab22-232e4a40216d
//
// This source code is licensed under the Business Source License 1.1

// REQ-1996: a Logs source is in the source pick list under File; its form names the files and
// their format, a pattern when the format is the source's own, and shows what the files hold
// before the source is saved.

import { afterEach, describe, expect, it, vi } from "vitest";
import { useState } from "react";
import { fireEvent, renderInForm, screen, waitFor } from "../../../test-utils/render";
import { LogsFields } from "../LogsFields";
import { SOURCE_TYPES } from "../constants";
import { logsFieldsFromMapping, logsMapping, logsMissing, type LogFieldsOf } from "../logs";
import { seedSource } from "../sourceSeed";
import type { Source } from "../../../types/admin";

const FORMATS = [
  { name: "rfc3164", label: "BSD syslog (RFC 3164)", group: "core", pattern: false },
  { name: "jsonl", label: "JSON lines", group: "core", pattern: false },
  { name: "regex", label: "Regular expression", group: "custom", pattern: true },
];

const PRESETS = [
  {
    name: "postgresql",
    formats: ["postgresql_stderr", "postgresql_csvlog"],
    source_type: null,
    credential: [],
  },
  { name: "snowflake", formats: [], source_type: "snowflake", credential: ["warehouse", "role"] },
];
const CATALOG = { formats: FORMATS, presets: PRESETS };

vi.mock("../../../hooks/useAdminQueries", async (original) => ({
  ...(await original<object>()),
  useSources: () => ({
    sources: [
      { id: "orders-pg", type: "postgresql" },
      { id: "warehouse", type: "snowflake" },
    ],
  }),
}));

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
      <LogsFields sourceId="usage" fields={{ logs_format: "jsonl" }} setFields={vi.fn()} />,
    );
    expect(screen.getByTestId("logs-glob")).toBeInTheDocument();
    expect(screen.queryByTestId("logs-pattern")).not.toBeInTheDocument();
    rerender(<LogsFields sourceId="usage" fields={{ logs_format: "regex" }} setFields={vi.fn()} />);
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
        sourceId="usage"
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
        sourceId="usage"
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
      <LogsFields sourceId="usage" fields={{ logs_glob: "/var/log/x" }} setFields={vi.fn()} />,
    );
    expect(screen.getByTestId("logs-preview")).toBeDisabled();
  });
});

describe("a source of many logs (REQ-2451)", () => {
  const MANY = {
    logs: [
      {
        name: "orders_log",
        preset: "postgresql",
        glob: "/var/log/postgresql/*.log",
        describes: "orders-pg",
        line_prefix: "%m [%p] %u@%d ",
      },
      {
        name: "warehouse_log",
        preset: "snowflake",
        via: "warehouse",
        describes: "warehouse",
        credential: { username: "LOG_READER", password: "${secret:SF_LOGS}", role: "AUDITOR" },
      },
      {
        name: "app",
        glob: "/var/log/app.log",
        format: "jsonl",
        kind: "usage",
        mapping: { x: "y" },
      },
    ],
  };

  let saved: LogFieldsOf;
  function Form({ mapping }: { mapping: object }) {
    const [fields, setFields] = useState(logsFieldsFromMapping(JSON.stringify(mapping)));
    saved = fields;
    return <LogsFields sourceId="usage" fields={fields} setFields={setFields} />;
  }
  const open = async (mapping: object) => {
    vi.stubGlobal(
      "fetch",
      vi.fn(() => answer(CATALOG)),
    );
    renderInForm(<Form mapping={mapping} />);
    await waitFor(() => expect(fetch).toHaveBeenCalled());
    await screen.findAllByTestId(/^logs-(\d-)?preset$/);
  };

  it("is saved as it was opened, with what the form has no field for", () => {
    expect(logsMapping(logsFieldsFromMapping(JSON.stringify(MANY)))).toEqual(MANY);
    const single = { glob: "/var/log/x", format: "jsonl" };
    expect(logsMapping(logsFieldsFromMapping(JSON.stringify(single)))).toEqual(single);
  });

  it("gives the first log the source's name when a second is added", async () => {
    await open({ glob: "/var/log/x", format: "jsonl" });
    expect(screen.queryByTestId("logs-0-name")).not.toBeInTheDocument();
    fireEvent.click(screen.getByTestId("logs-add"));
    fireEvent.change(screen.getByTestId("logs-1-name"), { target: { value: "web" } });
    fireEvent.change(screen.getByTestId("logs-1-glob"), { target: { value: "/var/log/web" } });
    expect(logsMapping(saved)).toEqual({
      logs: [
        { name: "usage", glob: "/var/log/x", format: "jsonl" },
        { name: "web", glob: "/var/log/web", format: "" },
      ],
    });
    fireEvent.click(screen.getByTestId("logs-0-remove"));
    expect(screen.queryByTestId("logs-1-name")).not.toBeInTheDocument();
    expect(screen.getByTestId("logs-0-name")).toHaveValue("web");
  });

  it("shows each log by what it is read from", async () => {
    await open(MANY);
    expect(screen.getByTestId("logs-0-glob")).toHaveValue("/var/log/postgresql/*.log");
    expect(screen.getByTestId("logs-0-line-prefix")).toHaveValue("%m [%p] %u@%d ");
    expect(screen.queryByTestId("logs-0-own-login")).not.toBeInTheDocument();
    expect(screen.queryByTestId("logs-1-glob")).not.toBeInTheDocument();
    expect(screen.getByTestId("logs-1-via")).toHaveValue("warehouse");
    expect(screen.getByTestId("logs-1-role")).toHaveValue("AUDITOR");
    expect(screen.queryByTestId("logs-2-describes")).not.toBeInTheDocument();
  });

  it("asks for no login until a separate one is wanted, and drops it when it is not", async () => {
    await open({ preset: "snowflake", via: "warehouse", describes: "warehouse" });
    expect(screen.queryByTestId("logs-username")).not.toBeInTheDocument();
    expect(screen.getByTestId("logs-preview")).toBeEnabled();
    fireEvent.click(screen.getByTestId("logs-own-login"));
    expect(screen.getByTestId("logs-preview")).toBeDisabled();
    fireEvent.change(screen.getByTestId("logs-username"), { target: { value: "LOG_READER" } });
    fireEvent.change(screen.getByTestId("logs-password"), {
      target: { value: "${secret:SF_LOGS}" },
    });
    expect(logsMapping(saved).credential).toEqual({
      username: "LOG_READER",
      password: "${secret:SF_LOGS}",
    });
    fireEvent.click(screen.getByTestId("logs-own-login"));
    expect(logsMapping(saved)).toEqual({
      preset: "snowflake",
      via: "warehouse",
      describes: "warehouse",
    });
  });

  it("shows no log what another's preview found", async () => {
    await open(MANY);
    vi.stubGlobal(
      "fetch",
      vi.fn(() => answer(PREVIEW)),
    );
    fireEvent.click(screen.getByTestId("logs-0-preview"));
    await screen.findByTestId("logs-0-preview-result");
    fireEvent.click(screen.getByTestId("logs-0-remove"));
    expect(screen.getByTestId("logs-0-name")).toHaveValue("warehouse_log");
    expect(screen.queryByTestId("logs-0-preview-result")).not.toBeInTheDocument();
  });
});
