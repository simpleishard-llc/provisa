// Copyright (c) 2026 Kenneth Stott
// Canary: 24cab9c9-d575-4e1c-939b-d6bb760d4a9c
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A call handed to the OpenAPI docs with autoRun (NL "Open in OpenAPI", Polly) is opened in the
// docs, whether the page was just opened or was already open.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter, useNavigate } from "react-router-dom";

vi.mock("../context/AuthContext", () => ({
  useAuth: () => ({
    role: { id: "org_admin" },
    selectedRoles: [{ id: "org_admin" }],
    loading: false,
  }),
}));
// One Set for every render, as the provider's state is: a new one each render re-runs every
// effect that depends on it, and one whose answer re-renders the page then runs without end.
const checkedDomains = vi.hoisted(() => new Set<string>());
vi.mock("../context/DomainFilterContext", () => ({
  useDomainFilter: () => ({
    checkedDomains,
    domains: [],
    domainsEnabled: true,
    domainsPending: false,
  }),
}));

import { OpenApiPage } from "../pages/OpenApiPage";
import { readScreen } from "../mcp/screenState";

function Polly({ path }: { path: string }) {
  const navigate = useNavigate();
  return (
    <button
      onClick={() =>
        navigate("/openapi", { state: { openApiUrl: `GET /data/rest${path}`, autoRun: true } })
      }
    >
      {path}
    </button>
  );
}

/** What Swagger UI's store holds, as the docs page offers it (window.ui, openapi_spec.py): each
 * parameter's value by `query.<name>`. Unless a test says otherwise it is what its field shows, as
 * a store that has caught up with its fields holds. */
function docsHold(
  frame: HTMLIFrameElement,
  lists: Record<string, () => unknown> = {},
  requestBody: () => unknown = () => null,
) {
  const doc = frame.contentDocument!;
  const held = () => {
    const values: Record<string, unknown> = {};
    for (const row of doc.querySelectorAll("tr[data-param-name]")) {
      const name = row.getAttribute("data-param-name")!;
      const field = row.querySelector<HTMLInputElement>("input, textarea");
      values[`query.${name}`] = name in lists ? lists[name]() : field?.value || null;
    }
    return values;
  };
  (frame.contentWindow as unknown as { ui: unknown }).ui = {
    specSelectors: { parameterValues: () => ({ toJS: held }) },
    oas3Selectors: { requestBodyValue: requestBody },
  };
}

/** Swagger UI's operation blocks, as the drive routine finds them; records each one opened. */
function stockDocs(doc: Document, opened: string[]) {
  doc.body.innerHTML = ["/pet-store/users", "/pet-store/inquiries"]
    .map(
      (p) => `<div class="opblock"><span class="opblock-summary-method">GET</span>
        <span data-path="${p}"></span><button class="opblock-summary-control"></button></div>`,
    )
    .join("");
  doc.querySelectorAll(".opblock").forEach((block) => {
    block.querySelector("button")!.addEventListener("click", () => {
      opened.push(block.querySelector("[data-path]")!.getAttribute("data-path")!);
      block.classList.add("is-open");
    });
  });
}

describe("OpenApiPage — a hand-off while the page is open", () => {
  beforeEach(() => {
    Element.prototype.scrollIntoView = () => undefined;
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response("<html><body></body></html>", { status: 200 })),
    );
  });

  it("opens each handed call in the docs", async () => {
    const opened: string[] = [];
    const { container } = render(
      <MantineProvider>
        <MemoryRouter initialEntries={["/openapi"]}>
          <Polly path="/pet-store/users" />
          <Polly path="/pet-store/inquiries" />
          <OpenApiPage />
        </MemoryRouter>
      </MantineProvider>,
    );
    const frame = await waitFor(() => {
      const f = container.querySelector("iframe");
      expect(f).not.toBeNull();
      return f as HTMLIFrameElement;
    });
    // jsdom lays nothing out, so the frame's own elements cannot scroll.
    (
      frame.contentWindow as unknown as { Element: typeof Element }
    ).Element.prototype.scrollIntoView = () => undefined;
    stockDocs(frame.contentDocument!, opened);
    docsHold(frame);
    fireEvent.load(frame);

    act(() => screen.getByText("/pet-store/users").click());
    await waitFor(() => expect(opened).toContain("/pet-store/users"));

    act(() => screen.getByText("/pet-store/inquiries").click());
    await waitFor(() => expect(opened).toContain("/pet-store/inquiries"));
  });
});

describe("OpenApiPage — a handed call's response (REQ-2010)", () => {
  beforeEach(() => {
    Element.prototype.scrollIntoView = () => undefined;
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response("<html><body></body></html>", { status: 200 })),
    );
  });

  it("marks the page answered once the call's response is in, and not before", async () => {
    const { container } = render(
      <MantineProvider>
        <MemoryRouter initialEntries={["/openapi"]}>
          <Polly path="/pet-store/users" />
          <OpenApiPage />
        </MemoryRouter>
      </MantineProvider>,
    );
    const frame = await waitFor(() => {
      const f = container.querySelector("iframe");
      expect(f).not.toBeNull();
      return f as HTMLIFrameElement;
    });
    (
      frame.contentWindow as unknown as { Element: typeof Element }
    ).Element.prototype.scrollIntoView = () => undefined;
    const doc = frame.contentDocument!;
    // One operation whose Execute answers only when the test says so.
    doc.body.innerHTML = `<div class="opblock"><span class="opblock-summary-method">GET</span>
      <span data-path="/pet-store/users"></span><button class="opblock-summary-control"></button>
      <button class="btn execute opblock-control__btn"></button><div class="responses-wrapper"></div></div>`;
    let executed = false;
    doc.querySelector(".execute")!.addEventListener("click", () => {
      executed = true;
    });
    docsHold(frame);
    fireEvent.load(frame);
    const page = container.querySelector(".openapi-page")!;

    act(() => screen.getByText("/pet-store/users").click());
    await waitFor(() => expect(executed).toBe(true));
    expect(page.hasAttribute("data-answered")).toBe(false);
    doc.querySelector(".responses-wrapper")!.innerHTML = '<pre class="microlight">[]</pre>';
    await waitFor(() => expect(page.hasAttribute("data-answered")).toBe(true));
  });
});

describe("OpenApiPage — a handed call with a table's parameters", () => {
  beforeEach(() => {
    Element.prototype.scrollIntoView = () => undefined;
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response("<html><body></body></html>", { status: 200 })),
    );
  });

  it("types the parameters' JSON into their textarea and runs the call", async () => {
    const { container } = render(
      <MantineProvider>
        <MemoryRouter initialEntries={["/openapi"]}>
          <Polly path='/store/reviews_matching?params={"phrase":"battery%20dies"}&limit=5' />
          <OpenApiPage />
        </MemoryRouter>
      </MantineProvider>,
    );
    const frame = await waitFor(() => {
      const f = container.querySelector("iframe");
      expect(f).not.toBeNull();
      return f as HTMLIFrameElement;
    });
    (
      frame.contentWindow as unknown as { Element: typeof Element }
    ).Element.prototype.scrollIntoView = () => undefined;
    const doc = frame.contentDocument!;
    doc.body.innerHTML = `<div class="opblock"><span class="opblock-summary-method">GET</span>
      <span data-path="/store/reviews_matching"></span><button class="opblock-summary-control"></button>
      <table><tr data-param-name="params"><td><textarea></textarea></td></tr>
      <tr data-param-name="limit"><td><input /></td></tr></table>
      <button class="btn execute opblock-control__btn"></button></div>`;
    let executed = false;
    doc.querySelector(".execute")!.addEventListener("click", () => {
      executed = true;
    });
    docsHold(frame);
    fireEvent.load(frame);

    act(() => screen.getByRole("button", { name: /reviews_matching/ }).click());
    await waitFor(() => expect(executed).toBe(true), { timeout: 5000 });
    expect(doc.querySelector("textarea")!.value).toBe('{"phrase":"battery dies"}');
    expect(doc.querySelector("input")!.value).toBe("5");
  });
});

describe("OpenApiPage — docs that render after the frame has loaded", () => {
  beforeEach(() => {
    Element.prototype.scrollIntoView = () => undefined;
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response("<html><body></body></html>", { status: 200 })),
    );
  });

  it("drives the handed call once its operation appears, seconds later", async () => {
    // The frame's load fires before Swagger UI has fetched the spec and rendered it; a sandbox's
    // spec took longer than 2 s, and the call was never made.
    const opened: string[] = [];
    const { container } = render(
      <MantineProvider>
        <MemoryRouter initialEntries={["/openapi"]}>
          <Polly path="/pet-store/users" />
          <OpenApiPage />
        </MemoryRouter>
      </MantineProvider>,
    );
    const frame = await waitFor(() => {
      const f = container.querySelector("iframe");
      expect(f).not.toBeNull();
      return f as HTMLIFrameElement;
    });
    (
      frame.contentWindow as unknown as { Element: typeof Element }
    ).Element.prototype.scrollIntoView = () => undefined;
    fireEvent.load(frame);
    act(() => screen.getByText("/pet-store/users").click());
    await new Promise((resolve) => setTimeout(resolve, 3000));
    expect(opened).toEqual([]);
    stockDocs(frame.contentDocument!, opened);
    docsHold(frame);
    await waitFor(() => expect(opened).toContain("/pet-store/users"), { timeout: 2000 });
  }, 10000);
});

describe("OpenApiPage — what a handed call carries", () => {
  function Hand({ state }: { state: Record<string, unknown> }) {
    const navigate = useNavigate();
    return <button onClick={() => navigate("/openapi", { state })}>hand</button>;
  }

  /** One operation as Swagger UI renders it: a free field, a JSON field, an enum multi-select. */
  const OPERATION = `<div class="opblock"><span class="opblock-summary-method">GET</span>
    <span data-path="/pet-store/users"></span><button class="opblock-summary-control"></button>
    <table><tr data-param-name="limit"><td><input /></td></tr>
    <tr data-param-name="filter" data-param-in="query"><td><button class="json-schema-form-item-add">Add object item</button></td></tr>
    <tr data-param-name="fields"><td><select multiple><option value="id">id</option>
      <option value="name">name</option><option value="age">age</option></select></td></tr>
    </table></div>
    <div class="opblock"><span class="opblock-summary-method">POST</span>
    <span data-path="/pet-store/commands/ship"></span>
    <button class="opblock-summary-control"></button>
    <div class="opblock-section-request-body"><textarea></textarea></div></div>`;

  async function page(state: Record<string, unknown>) {
    const { container } = render(
      <MantineProvider>
        <MemoryRouter initialEntries={["/openapi"]}>
          <Hand state={state} />
          <OpenApiPage />
        </MemoryRouter>
      </MantineProvider>,
    );
    const frame = await waitFor(() => {
      const f = container.querySelector("iframe");
      expect(f).not.toBeNull();
      return f as HTMLIFrameElement;
    });
    (
      frame.contentWindow as unknown as { Element: typeof Element }
    ).Element.prototype.scrollIntoView = () => undefined;
    const doc = frame.contentDocument!;
    doc.body.innerHTML = OPERATION;
    // Swagger UI's "Add item" editor: each press adds a field for one item.
    const items = doc.querySelector('tr[data-param-name="filter"] td')!;
    items.querySelector("button")!.addEventListener("click", () => {
      items.appendChild(doc.createElement("textarea"));
    });
    doc.querySelectorAll(".opblock").forEach((block) => {
      block.querySelector(".opblock-summary-control")!.addEventListener("click", () => {
        block.classList.add("is-open");
      });
    });
    fireEvent.load(frame);
    act(() => screen.getByText("hand").click());
    return doc;
  }

  async function inputs() {
    const read = await readScreen(1000);
    if (typeof read === "string") throw new Error(read);
    return read.inputs;
  }

  beforeEach(() => {
    Element.prototype.scrollIntoView = () => undefined;
    window.history.pushState({}, "", "/openapi");
    HTMLElement.prototype.checkVisibility = () => true;
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response("<html><body></body></html>", { status: 200 })),
    );
  });

  const filter = '[{"field":"age","comparator":"gt","value":3}]';

  it("fills fields, filter and limit in without running when autoRun is not asked", async () => {
    const q = `limit=5&fields=id,name&filter=${encodeURIComponent(filter)}`;
    await page({ openApiUrl: `GET /data/rest/pet-store/users?${q}` });
    await waitFor(async () =>
      expect(await inputs()).toMatchObject({
        operation: "GET /pet-store/users",
        parameters: { limit: "5", fields: "id,name", filter },
        status: "idle",
      }),
    );
  });

  it("refuses a parameter the operation does not take, rather than run wider", async () => {
    await page({ openApiUrl: "GET /data/rest/pet-store/users?region=EU", autoRun: true });
    await waitFor(
      async () =>
        expect(await inputs()).toMatchObject({
          status: "failed",
          error: "GET /data/rest/pet-store/users has no parameter region",
        }),
      { timeout: 4000 },
    );
  });

  it("writes a POST's body into its request body", async () => {
    await page({
      openApiUrl: "POST /data/rest/pet-store/commands/ship",
      openApiBody: { id: 7 },
    });
    await waitFor(async () => {
      const shown = await inputs();
      expect(shown?.operation).toBe("POST /pet-store/commands/ship");
      expect(JSON.parse(String(shown?.body))).toEqual({ id: 7 });
    });
  });
});

// NL "Open in OpenAPI" hands a row read with ?fields= dot-paths through relationships (REQ-1929).
// A table with relationships takes `fields` as a list of strings, which Swagger UI renders as an
// "Add item" editor of text inputs, not a multi-select; and it fills the JSON `filter` list with an
// example item. The call that runs is the one handed over: every field, the limit, no example filter.
describe("OpenApiPage — NL's row read with nested fields", () => {
  const FIELDS = [
    "id",
    "breedName",
    "role",
    "breed.name",
    "breed.pets.id",
    "breed.pets.name",
    "breed.pets.species",
    "employee.id",
    "employee.firstName",
    "employee.lastName",
  ];

  beforeEach(() => {
    Element.prototype.scrollIntoView = () => undefined;
    window.history.pushState({}, "", "/openapi");
    HTMLElement.prototype.checkVisibility = () => true;
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response("<html><body></body></html>", { status: 200 })),
    );
  });

  /** Swagger UI's "Add item" editor: each press adds one item, a field and its remove button, and
   * `list` is the value the call is built from. A plain editor reports a field's value as it is
   * typed. A `debounced` one is Swagger UI's (JsonSchema_array over react-debounce-input): a field
   * reports its value 350 ms after typing pauses, the report and an added field each land a render
   * later, and a press builds the longer list from the list as last rendered, so a report still on
   * its way when an item is added is lost. */
  function itemEditor(
    doc: Document,
    row: Element,
    field: "input" | "textarea",
    example?: string,
    debounced = false,
  ) {
    const cell = row.querySelector("td")!;
    const add = cell.querySelector(".json-schema-form-item-add")!;
    let list: string[] = [];
    let queued: Array<() => void> = [];
    const fields = () => Array.from(cell.querySelectorAll<HTMLInputElement>(field));
    const report = (input: HTMLInputElement) => {
      const set = () => {
        list = list.map((v, i) => (i === fields().indexOf(input) ? input.value : v));
      };
      if (!debounced) {
        set();
        return;
      }
      // The report's render waits behind the press's (a press renders first), and the whole docs
      // page renders with it: it lands well after the next press, which drops it.
      setTimeout(() => {
        queued.push(set);
        setTimeout(() => {
          for (const update of queued.splice(0)) update();
        }, 100);
      }, 350);
    };
    const addItem = (value: string) => {
      const item = doc.createElement("div");
      item.className = "json-schema-form-item";
      const input = doc.createElement(field) as HTMLInputElement;
      input.value = value;
      // The longer list replaces the list, reports not yet landed included.
      queued = [];
      list = [...list, value];
      input.addEventListener("input", () => report(input));
      const remove = doc.createElement("button");
      remove.className = "json-schema-form-item-remove";
      remove.addEventListener("click", () => {
        list = list.filter((_, i) => i !== fields().indexOf(input));
        item.remove();
      });
      item.append(input, remove);
      // Swagger UI renders the added field a render after the press.
      if (debounced) setTimeout(() => cell.insertBefore(item, add), 0);
      else cell.insertBefore(item, add);
    };
    add.addEventListener("click", () => addItem(""));
    if (example !== undefined) addItem(example);
    return () => list;
  }

  it.each([
    ["an editor that keeps each field's value", false],
    ["Swagger UI's debounced editor, whose late reports a press of Add item drops", true],
  ])(
    "fills every nested field and the limit, empties the example filter, and runs: %s",
    async (_name, debounced) => {
      const { container } = render(
        <MantineProvider>
          <MemoryRouter initialEntries={["/openapi"]}>
            <Polly path={`/shelter/assignments?fields=${FIELDS.join(",")}&limit=20`} />
            <OpenApiPage />
          </MemoryRouter>
        </MantineProvider>,
      );
      const frame = await waitFor(() => {
        const f = container.querySelector("iframe");
        expect(f).not.toBeNull();
        return f as HTMLIFrameElement;
      });
      (
        frame.contentWindow as unknown as { Element: typeof Element }
      ).Element.prototype.scrollIntoView = () => undefined;
      const doc = frame.contentDocument!;
      doc.body.innerHTML = `<div class="opblock"><span class="opblock-summary-method">GET</span>
      <span data-path="/shelter/assignments"></span><button class="opblock-summary-control"></button>
      <table><tr data-param-name="limit"><td><input /></td></tr>
      <tr data-param-name="offset"><td><input /></td></tr>
      <tr data-param-name="fields"><td><button class="json-schema-form-item-add">Add item</button></td></tr>
      <tr data-param-name="filter"><td><button class="json-schema-form-item-add">Add object item</button></td></tr>
      </table><button class="btn execute opblock-control__btn"></button></div>`;
      const fieldsList = itemEditor(
        doc,
        doc.querySelector('tr[data-param-name="fields"]')!,
        "input",
        undefined,
        debounced,
      );
      const filterList = itemEditor(
        doc,
        doc.querySelector('tr[data-param-name="filter"]')!,
        "textarea",
        '{"field":"id","op":"string","value":"string"}',
      );
      const block = doc.querySelector(".opblock")!;
      block.querySelector(".opblock-summary-control")!.addEventListener("click", () => {
        block.classList.add("is-open");
      });
      // The list the call is built from, as it is when Execute is pressed.
      let executed = false;
      let sent: string[] = [];
      doc.querySelector(".execute")!.addEventListener("click", () => {
        executed = true;
        sent = fieldsList();
      });
      docsHold(frame, { fields: fieldsList, filter: filterList });
      fireEvent.load(frame);

      act(() => screen.getByRole("button", { name: /shelter\/assignments/ }).click());
      await waitFor(() => expect(executed).toBe(true), { timeout: 8000 });
      const typed = Array.from(
        doc.querySelectorAll<HTMLInputElement>('tr[data-param-name="fields"] input'),
        (i) => i.value,
      );
      expect(typed).toEqual(FIELDS);
      // It held every field when the call was made, each report landed on its own item.
      expect(sent).toEqual(FIELDS);
      expect(doc.querySelector<HTMLInputElement>('tr[data-param-name="limit"] input')!.value).toBe(
        "20",
      );
      expect(doc.querySelectorAll('tr[data-param-name="filter"] textarea')).toHaveLength(0);

      const read = await readScreen(1000);
      if (typeof read === "string") throw new Error(read);
      expect(read.inputs).toMatchObject({
        operation: "GET /shelter/assignments",
        parameters: { limit: "20", fields: FIELDS.join(",") },
      });
      expect(read.inputs?.parameters).not.toHaveProperty("filter");
    },
    15000,
  );
});

// Swagger UI builds the call from its store, and a field reports to it 350 ms after typing pauses
// (longer on a loaded page). Execute is pressed once the store holds the call handed over, and not
// pressed at all when it never does: the call that ran would be another one.
describe("OpenApiPage — Execute waits for the values the docs hold", () => {
  const PATH = "/meta/commands/provisa.query_metric";

  beforeEach(() => {
    Element.prototype.scrollIntoView = () => undefined;
    window.history.pushState({}, "", "/openapi");
    HTMLElement.prototype.checkVisibility = () => true;
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response("<html><body></body></html>", { status: 200 })),
    );
  });

  /** The metric command's operation, handed `metric=adoption_rate&dimensions=`; `held` is what the
   * store holds for each parameter. */
  async function handed(held: Record<string, () => unknown>) {
    const { container } = render(
      <MantineProvider>
        <MemoryRouter initialEntries={["/openapi"]}>
          <Polly path={`${PATH}?metric=adoption_rate&dimensions=`} />
          <OpenApiPage />
        </MemoryRouter>
      </MantineProvider>,
    );
    const frame = await waitFor(() => {
      const f = container.querySelector("iframe");
      expect(f).not.toBeNull();
      return f as HTMLIFrameElement;
    });
    (
      frame.contentWindow as unknown as { Element: typeof Element }
    ).Element.prototype.scrollIntoView = () => undefined;
    const doc = frame.contentDocument!;
    const row = (name: string) =>
      `<tr data-param-name="${name}" data-param-in="query"><td><input /></td></tr>`;
    doc.body.innerHTML = `<div class="opblock"><span class="opblock-summary-method">GET</span>
      <span data-path="${PATH}"></span><button class="opblock-summary-control"></button>
      <table>${["metric", "dimensions", "filters"].map(row).join("")}</table>
      <button class="btn execute opblock-control__btn"></button></div>`;
    const pressed: number[] = [];
    doc.querySelector(".execute")!.addEventListener("click", () => pressed.push(Date.now()));
    docsHold(frame, held);
    fireEvent.load(frame);
    act(() => screen.getByRole("button", { name: /query_metric/ }).click());
    return { doc, pressed };
  }

  it("presses it when the store holds them, however late, an empty value held as none", async () => {
    let heldAt: number | null = null;
    const started = Date.now();
    const { pressed } = await handed({
      metric: () => {
        if (Date.now() - started < 3500) return null;
        heldAt ??= Date.now();
        return "adoption_rate";
      },
    });
    await waitFor(() => expect(pressed).toHaveLength(1), { timeout: 8000 });
    expect(heldAt).not.toBeNull();
    expect(pressed[0]).toBeGreaterThanOrEqual(heldAt!);
  }, 15000);

  it.each([
    ["a handed value never held", { metric: () => null }, "metric"],
    ["a value the call does not name still held", { filters: () => "x > 1" }, "filters"],
  ])(
    "does not press it, and says which parameter: %s",
    async (_name, held, parameter) => {
      const { pressed } = await handed(held);
      await waitFor(
        async () => {
          const read = await readScreen(1000);
          if (typeof read === "string") throw new Error(read);
          expect(read.inputs).toMatchObject({
            status: "failed",
            error: `the docs do not hold ${parameter} as GET /data/rest${PATH} was handed it, so it was not run`,
          });
        },
        { timeout: 15000 },
      );
      expect(pressed).toEqual([]);
    },
    20000,
  );
});
