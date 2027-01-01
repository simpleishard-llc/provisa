// Copyright (c) 2026 Kenneth Stott
// Canary: 6e2d9b04-1fa7-4c53-8d86-a40b7c5e9f13
//
// This source code is licensed under the Business Source License 1.1

// REQ-2451: a registered source's own log in that source's form: its switch, how it stands, what it
// is read with, and the offer to attach the log a Logs source has been reading.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useState } from "react";
import { fireEvent, render, renderInForm, screen, waitFor } from "../../../test-utils/render";
import { FormRead } from "../../../components/form/FormLayout";
import { HeldLogFields } from "../HeldLogFields";
import { HeldLogOffer } from "../HeldLogOffer";
import { heldLogFields, holdsLog, mappingWithHeldLog } from "../heldLog";
import { duplicateSeed } from "../sourceDuplicate";
import { seedSource } from "../sourceSeed";
import type { LogFieldsOf } from "../logs";
import type { Source } from "../../../types/admin";

const attachLog = vi.hoisted(() => vi.fn());
vi.mock("../../../hooks/useAdminQueries", async (original) => ({
  ...(await original<object>()),
  useAttachLog: () => ({ attachLog, loading: false }),
}));

const CATALOG = {
  formats: ["postgresql_csvlog", "postgresql_stderr", "jsonl"].map((name) => ({
    name,
    group: "databases",
    pattern: false,
  })),
  presets: [
    {
      name: "postgresql",
      formats: ["postgresql_stderr", "postgresql_csvlog"],
      source_type: "postgresql",
      files: true,
      credential: [],
    },
  ],
};
const STATUS = {
  kind: "query",
  table_id: 7,
  table: "orders_pg_query_log",
  read_at: "2026-12-23T14:00:00+00:00",
  rows: 1234,
  error: null,
};

let held: { logs: object[]; offers: object[] };
beforeEach(() => {
  held = { logs: [], offers: [] };
  attachLog.mockReset();
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string) =>
      Promise.resolve(new Response(JSON.stringify(url.includes("/held") ? held : CATALOG))),
    ),
  );
});
afterEach(() => vi.unstubAllGlobals());

let log: LogFieldsOf;
const onAttached = vi.fn();
function Form({ type, start }: { type: string; start: LogFieldsOf }) {
  const [fields, setFields] = useState(start);
  return (
    <HeldLogFields
      type={type}
      sourceId="orders-pg"
      log={fields}
      setLog={(changed) => {
        log = changed;
        setFields(changed);
      }}
    />
  );
}
const open = async (type: string, start: LogFieldsOf = {}) => {
  log = start;
  renderInForm(<Form type={type} start={start} />);
  await waitFor(() => expect(fetch).toHaveBeenCalledTimes(2));
};
const saved = (type: string, stored: string | null = null) => {
  const json = mappingWithHeldLog(type, stored, log);
  return json === undefined ? undefined : JSON.parse(json);
};

describe("a source's own log in its mapping", () => {
  it("is kept by the types that have one Provisa reads", () => {
    expect([holdsLog("postgresql"), holdsLog("snowflake")]).toEqual([true, true]);
    expect([holdsLog("mysql"), holdsLog("logs")]).toEqual([false, false]);
    // The system's own source is of a type the form does not offer.
    expect(holdsLog("derived")).toBe(false);
  });

  it("is saved as it was opened, beside what else the mapping holds", () => {
    for (const [type, mapping] of [
      ["postgresql", { log: { query: { on: true, glob: "/pg/*.log", line_prefix: "%m " } } }],
      ["postgresql", { other: 1, log: { query: { on: false, glob: "/pg/*.csv" } } }],
      [
        "snowflake",
        {
          log: {
            query: {
              on: true,
              credential: { username: "R", password: "${secret:SF}", role: "AUDITOR" },
            },
          },
        },
      ],
    ] as const) {
      const json = JSON.stringify(mapping);
      expect(JSON.parse(mappingWithHeldLog(type, json, heldLogFields(json))!)).toEqual(mapping);
    }
  });

  it("is nothing for a source whose log was never set", () => {
    expect(mappingWithHeldLog("postgresql", null, heldLogFields(null))).toBeUndefined();
    expect(mappingWithHeldLog("postgresql", '{"other":1}', {})).toBe('{"other":1}');
  });

  it("opens with the source, and is left out of its duplicate", () => {
    const source = {
      id: "orders-pg",
      type: "postgresql",
      mappingJson: JSON.stringify({ log: { query: { on: true, glob: "/pg/*.csv" } } }),
    } as unknown as Source;
    const seed = seedSource(source, null);
    expect(seed.form.log).toEqual({ logs_on: "true", logs_glob: "/pg/*.csv" });
    expect(duplicateSeed(seed).seed.form.log).toBeUndefined();
  });
});

describe("HeldLogFields", () => {
  it("asks where a PostgreSQL server writes its log once it is switched on, and nothing else", async () => {
    await open("postgresql");
    expect(screen.queryByTestId("held-log-glob")).not.toBeInTheDocument();
    fireEvent.click(screen.getByTestId("held-log-on"));
    expect(screen.getByTestId("held-log-preview")).toBeDisabled();
    fireEvent.change(screen.getByTestId("held-log-glob"), { target: { value: "/pg/*.csv" } });
    expect(screen.queryByTestId("held-log-describes")).not.toBeInTheDocument();
    expect(screen.queryByTestId("held-log-own-login")).not.toBeInTheDocument();
    expect(saved("postgresql")).toEqual({ log: { query: { on: true, glob: "/pg/*.csv" } } });
    fireEvent.click(screen.getByTestId("held-log-on"));
    expect(saved("postgresql")).toEqual({ log: { query: { on: false, glob: "/pg/*.csv" } } });
  });

  it("asks for the line prefix of a plain log only", async () => {
    await open("postgresql", { logs_on: "true" });
    const files = (glob: string) =>
      fireEvent.change(screen.getByTestId("held-log-glob"), { target: { value: glob } });
    const prefix = () => screen.queryByTestId("held-log-line-prefix");
    const choose = async (name: string) => {
      fireEvent.click(screen.getByTestId("held-log-format"));
      fireEvent.click(await screen.findByRole("option", { name, hidden: true }));
    };
    files("/pg/*.csv");
    expect(prefix()).toBeNull();
    files("/pg/*.json");
    expect(prefix()).toBeNull();
    files("/pg/*.log");
    fireEvent.change(prefix()!, { target: { value: "%m %u " } });
    // One that is set makes the files plain, whatever their name.
    files("/pg/*.csv");
    expect(prefix()).toHaveValue("%m %u ");
    await choose("PostgreSQL csvlog");
    expect(prefix()).toBeNull();
    expect(saved("postgresql")).toEqual({
      log: { query: { on: true, glob: "/pg/*.csv", format: "postgresql_csvlog" } },
    });
    await choose("PostgreSQL log (stderr)");
    expect(prefix()).toHaveValue("");
  });

  it("asks a Snowflake source for no login until a separate one is wanted", async () => {
    await open("snowflake", { logs_on: "true" });
    expect(screen.queryByTestId("held-log-glob")).not.toBeInTheDocument();
    expect(screen.queryByTestId("held-log-username")).not.toBeInTheDocument();
    expect(saved("snowflake")).toEqual({ log: { query: { on: true } } });
    fireEvent.click(screen.getByTestId("held-log-own-login"));
    fireEvent.change(screen.getByTestId("held-log-username"), { target: { value: "LOG_READER" } });
    fireEvent.change(screen.getByTestId("held-log-password"), {
      target: { value: "${secret:SF_LOGS}" },
    });
    fireEvent.change(screen.getByTestId("held-log-role"), { target: { value: "AUDITOR" } });
    expect(saved("snowflake").log.query.credential).toEqual({
      username: "LOG_READER",
      password: "${secret:SF_LOGS}",
      role: "AUDITOR",
    });
    fireEvent.click(screen.getByTestId("held-log-own-login"));
    expect(saved("snowflake")).toEqual({ log: { query: { on: true } } });
  });

  it("says how the log stands, and why its last read failed", async () => {
    held.logs = [{ ...STATUS, error: "the query log of orders-pg: no privilege" }];
    await open("postgresql", { logs_on: "true", logs_glob: "/pg/*.csv" });
    expect(
      await screen.findByText(/orders_pg_query_log: 1,234 rows, last read/),
    ).toBeInTheDocument();
    // The time is a RelativeTime (REQ-2277 rule 13), in the sentence.
    expect(screen.getByTestId("held-log-status").querySelector("time")).toHaveAttribute(
      "datetime",
      STATUS.read_at,
    );
    expect(screen.getByTestId("held-log-error")).toHaveTextContent("no privilege");
  });

  it("says it where the source is read, without its edit form", async () => {
    held.logs = [{ ...STATUS, error: "no privilege" }];
    render(
      <FormRead testId="read">
        <Form type="postgresql" start={{ logs_on: "true", logs_glob: "/pg/*.csv" }} />
      </FormRead>,
    );
    const row = (await screen.findByText("Log table")).closest(".form-field");
    expect(row).toHaveTextContent("orders_pg_query_log: 1,234 rows, last read");
    expect(row).toHaveTextContent("no privilege");
    expect(row?.parentElement).toBe(screen.getByTestId("read"));
  });
});

describe("HeldLogOffer", () => {
  it("offers the log a Logs source reads, and attaches it", async () => {
    held.offers = [{ logs_source: "billing-files", kind: "query" }];
    attachLog.mockResolvedValueOnce({ success: false, message: "not now" });
    attachLog.mockResolvedValueOnce({ success: true, message: "" });
    render(<HeldLogOffer sourceId="orders-pg" onAttached={onAttached} />);
    const offer = await screen.findByTestId("held-log-offer");
    expect(offer).toHaveTextContent("billing-files reads the log of this database");
    fireEvent.click(screen.getByTestId("held-log-attach"));
    await waitFor(() => expect(offer).toHaveTextContent("not now"));
    expect(onAttached).not.toHaveBeenCalled();
    held = { logs: [STATUS], offers: [] };
    fireEvent.click(screen.getByTestId("held-log-attach"));
    await waitFor(() => expect(onAttached).toHaveBeenCalledOnce());
    // It is this source's now: nothing is offered.
    await waitFor(() => expect(offer).not.toBeInTheDocument());
    expect(attachLog).toHaveBeenLastCalledWith("orders-pg", "billing-files");
  });
});
