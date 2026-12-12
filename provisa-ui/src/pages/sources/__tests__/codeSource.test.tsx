// Copyright (c) 2026 Kenneth Stott
// Canary: c01d8efb-d807-49f3-ab4f-e302f770f1ae
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1984, REQ-1993: a Node or Python source is its code -- a package at an exact version (with a
// lockfile beside code that carries none), a Git repository at a commit, or an uploaded archive -- and, for Node, the
// runtime it runs on. What the form holds is the source's mapping, and an edit refills the form.
// REQ-2104: the org secrets its code may read, picked by name.
// REQ-2105: the monthly cap on what its calls to the LLM service cost.
// REQ-2106: its non-secret settings, which its code reads through Provisa's services.
// REQ-2200: a Go source is a Go module at an exact version, its package and its go.sum.
// REQ-2227: a Rust source is a crate at an exact version, its crate directory and its Cargo.lock.
// REQ-1993 (amended 2026-11-25): code entered here, in the app's code editor in the source's
// language, with its dependency list, in every code language.

import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import { fireEvent, renderInForm, screen, waitFor, within } from "../../../test-utils/render";

const auth = vi.hoisted(() => ({ activeOrgId: "acme" as string | null }));
vi.mock("../../../context/AuthContext", () => ({ useAuth: () => auth }));
vi.mock("../../../api/codeUploads", () => ({
  uploadCodeArchive: vi.fn().mockResolvedValue("code-hash-1"),
  uploadLockfile: vi.fn().mockResolvedValue("lock-sha-1"),
}));

vi.mock("../../../api/secrets", () => ({
  fetchSecrets: vi.fn().mockResolvedValue({
    provider: { key: "stored", label: "Stored", writable: true },
    secrets: [{ name: "openrouter" }, { name: "stripe" }],
  }),
}));

import { uploadCodeArchive, uploadLockfile } from "../../../api/codeUploads";
import { fetchSecrets } from "../../../api/secrets";
import { CodeSourceFields } from "../CodeSourceFields";
import { codeFieldsFromMapping, codeMappingJson, missingCodeFields } from "../codeSource";
import { NO_CONNECTION_TYPES, SOURCE_TYPES } from "../constants";
import { editorOf, languageOf, typeInto } from "../../../test-utils/codeEditor";

describe("the source pick list", () => {
  it("offers Node.js, Python, Go and Rust as code sources, with no connection fields", () => {
    // REQ-2272: Spark is a database source (Cloud DW), not a code type.
    expect(SOURCE_TYPES.filter((s) => s.category === "Code").map((s) => s.value)).toEqual([
      "node",
      "python",
      "go",
      "rust",
    ]);
    expect(SOURCE_TYPES.find((s) => s.value === "rust")?.label).toBe("Rust");
    expect(SOURCE_TYPES.find((s) => s.value === "spark")?.category).toBe("Cloud DW");
    expect(["node", "python", "go", "rust"].every((t) => NO_CONNECTION_TYPES.has(t))).toBe(true);
    expect(NO_CONNECTION_TYPES.has("spark")).toBe(false);
  });
});

describe("what a code source saves", () => {
  it("is a package at its version, with the lockfile given beside it", () => {
    const fields = {
      code_origin: "package",
      code_package: " acme-rates ",
      code_version: "1.2.0",
      lockfile_upload: "lock-sha-1",
      lockfile_filename: "requirements.txt",
      code_entry: "rates",
    };
    const mapping = JSON.parse(codeMappingJson("python", fields));
    expect(mapping).toEqual({
      runtime: "python",
      code: { kind: "pypi", package: "acme-rates", version: "1.2.0" },
      lockfile: { filename: "requirements.txt", upload: "lock-sha-1" },
      entry: "rates",
    });
    expect(codeFieldsFromMapping(JSON.stringify(mapping))).toMatchObject({
      code_origin: "package",
      code_package: "acme-rates",
      lockfile_upload: "lock-sha-1",
      code_entry: "rates",
    });
  });

  it("is a Go module at its version, its package and the go.sum given beside it", () => {
    // REQ-2200: Go has one runtime, its package kind is gomod, and its entry is its package.
    const fields = {
      code_origin: "package",
      code_runtime: "bun",
      code_package: " github.com/acme/rates ",
      code_version: "v1.2.0",
      lockfile_upload: "lock-sha-1",
      lockfile_filename: "go.sum",
      code_entry: "feeds",
    };
    const mapping = JSON.parse(codeMappingJson("go", fields));
    expect(mapping).toEqual({
      runtime: "go",
      code: { kind: "gomod", package: "github.com/acme/rates", version: "v1.2.0" },
      lockfile: { filename: "go.sum", upload: "lock-sha-1" },
      entry: "feeds",
    });
    expect(codeFieldsFromMapping(JSON.stringify(mapping))).toMatchObject({
      code_origin: "package",
      code_package: "github.com/acme/rates",
      code_version: "v1.2.0",
      code_entry: "feeds",
    });
  });

  it("is a crate at its version, its crate directory and the Cargo.lock given beside it", () => {
    // REQ-2227: Rust has one runtime, its package kind is cargo, and its entry is its crate.
    const fields = {
      code_origin: "package",
      code_runtime: "bun",
      code_package: " acme-rates ",
      code_version: "1.2.0",
      lockfile_upload: "lock-sha-1",
      lockfile_filename: "Cargo.lock",
      code_entry: "feeds",
    };
    const mapping = JSON.parse(codeMappingJson("rust", fields));
    expect(mapping).toEqual({
      runtime: "rust",
      code: { kind: "cargo", package: "acme-rates", version: "1.2.0" },
      lockfile: { filename: "Cargo.lock", upload: "lock-sha-1" },
      entry: "feeds",
    });
    expect(codeFieldsFromMapping(JSON.stringify(mapping))).toMatchObject({
      code_origin: "package",
      code_package: "acme-rates",
      code_version: "1.2.0",
      lockfile_filename: "Cargo.lock",
      code_entry: "feeds",
    });
  });

  it("is a Rust crate from Git, an upload or a server directory, as every language's is", () => {
    const git = JSON.parse(
      codeMappingJson("rust", {
        code_origin: "git",
        code_repository: "https://github.com/acme/rates.git",
        code_commit: "b".repeat(40),
        code_subdirectory: "crates/rates",
      }),
    );
    expect(git).toEqual({
      runtime: "rust",
      code: {
        kind: "git",
        repository: "https://github.com/acme/rates.git",
        commit: "b".repeat(40),
        subdirectory: "crates/rates",
      },
    });
    const upload = JSON.parse(
      codeMappingJson("rust", {
        code_origin: "upload",
        code_upload: "code-hash-1",
        code_upload_filename: "rates.tgz",
      }),
    );
    expect(upload.code).toEqual({ kind: "upload", upload: "code-hash-1", filename: "rates.tgz" });
  });

  it("is a Git commit for Node on its runtime, with the lockfile given beside it", () => {
    const fields = {
      code_runtime: "bun",
      code_origin: "git",
      code_repository: "https://github.com/acme/rates.git",
      code_commit: "a".repeat(40),
      code_subdirectory: "pkg",
      lockfile_upload: "lock-sha-2",
      lockfile_filename: "bun.lock",
    };
    expect(JSON.parse(codeMappingJson("node", fields))).toEqual({
      runtime: "bun",
      code: {
        kind: "git",
        repository: fields.code_repository,
        commit: fields.code_commit,
        subdirectory: "pkg",
      },
      lockfile: { filename: "bun.lock", upload: "lock-sha-2" },
    });
  });

  it("is an uploaded archive with no lockfile when none is given", () => {
    expect(
      JSON.parse(codeMappingJson("python", { code_origin: "upload", code_upload: "h" })),
    ).toEqual({ runtime: "python", code: { kind: "upload", upload: "h" } });
  });

  it("keeps an uploaded archive's filename beside its hash, and reads it back", () => {
    const mapping = JSON.parse(
      codeMappingJson("python", {
        code_origin: "upload",
        code_upload: "e80be40c",
        code_upload_filename: "churn_model.tar.gz",
      }),
    );
    expect(mapping.code).toEqual({
      kind: "upload",
      upload: "e80be40c",
      filename: "churn_model.tar.gz",
    });
    expect(codeFieldsFromMapping(JSON.stringify(mapping))).toMatchObject({
      code_origin: "upload",
      code_upload: "e80be40c",
      code_upload_filename: "churn_model.tar.gz",
    });
  });

  it("declares org secrets by name, and keeps an ${env:...} reference as written", () => {
    const named = JSON.parse(
      codeMappingJson("python", {
        code_package: "acme-rates",
        code_version: "1.0.0",
        code_secrets: JSON.stringify({ openrouter: null }),
      }),
    );
    expect(named.secrets).toEqual(["openrouter"]);
    expect(codeFieldsFromMapping(JSON.stringify(named)).code_secrets).toBe(
      JSON.stringify({ openrouter: null }),
    );
    const written = { key: "${env:OPENROUTER_API_KEY}", openrouter: null };
    const both = JSON.parse(
      codeMappingJson("node", {
        ...codeFieldsFromMapping(JSON.stringify({ code: {}, secrets: written })),
      }),
    );
    expect(both.secrets).toEqual(written);
    expect(
      JSON.parse(codeMappingJson("python", { code_package: "a", code_version: "1" })),
    ).not.toHaveProperty("secrets");
  });

  it("keeps a monthly LLM cap, and none when the field is empty", () => {
    const capped = JSON.parse(
      codeMappingJson("python", { code_package: "a", code_version: "1", code_llm_cap: "12.5" }),
    );
    expect(capped.llm).toEqual({ cap_usd: 12.5 });
    expect(codeFieldsFromMapping(JSON.stringify(capped)).code_llm_cap).toBe("12.5");
    expect(
      codeFieldsFromMapping(JSON.stringify({ ...capped, llm: { cap_usd: 0 } })).code_llm_cap,
    ).toBe("0");
    expect(
      JSON.parse(
        codeMappingJson("python", { code_package: "a", code_version: "1", code_llm_cap: "" }),
      ),
    ).not.toHaveProperty("llm");
  });

  it("keeps how many workers it runs, and writes none for the one it runs by default", () => {
    // REQ-2131: a column transform's batches run side by side across the source's workers.
    const four = JSON.parse(
      codeMappingJson("python", { code_package: "a", code_version: "1", code_workers: "4" }),
    );
    expect(four.workers).toBe(4);
    expect(codeFieldsFromMapping(JSON.stringify(four)).code_workers).toBe("4");
    const one = JSON.parse(
      codeMappingJson("python", { code_package: "a", code_version: "1", code_workers: "1" }),
    );
    expect(one).not.toHaveProperty("workers");
    expect(codeFieldsFromMapping(JSON.stringify(one)).code_workers).toBe("1");
  });

  it("keeps its settings, one name = value to a line", () => {
    const mapping = JSON.parse(
      codeMappingJson("python", {
        code_package: "a",
        code_version: "1",
        code_settings: "region = eu-west\n\n threshold = 0.8 \nflag",
      }),
    );
    expect(mapping.settings).toEqual({ region: "eu-west", threshold: "0.8", flag: "" });
    expect(codeFieldsFromMapping(JSON.stringify(mapping)).code_settings).toBe(
      "region = eu-west\nthreshold = 0.8\nflag = ",
    );
    expect(
      JSON.parse(codeMappingJson("python", { code_package: "a", code_version: "1" })),
    ).not.toHaveProperty("settings");
  });

  it("needs what its origin names, and a full commit", () => {
    expect(missingCodeFields({ code_origin: "package", code_package: "p" })).toEqual([
      "code_version",
    ]);
    expect(
      missingCodeFields({ code_origin: "git", code_repository: "r", code_commit: "v1.0" }),
    ).toEqual(["code_commit"]);
    expect(missingCodeFields({ code_origin: "upload", code_upload: "h" })).toEqual([]);
    expect(missingCodeFields({ code_origin: "entered", code_source: " \n" })).toEqual([
      "code_source",
    ]);
    expect(missingCodeFields({ code_origin: "entered", code_source: "def f(): ..." })).toEqual([]);
  });

  it.each(["node", "python", "go", "rust"])(
    "is code entered here for %s, with its dependency list, and reads back",
    (type) => {
      const fields = {
        code_origin: "entered",
        code_runtime: "deno",
        code_source: "line one\n  line two\n",
        code_dependencies: "first@1.0.0\n\n  second@2.0.0  \n",
        lockfile_upload: "lock-sha-1",
        lockfile_filename: "lock",
      };
      const mapping = JSON.parse(codeMappingJson(type, fields));
      expect(mapping.code).toEqual({
        kind: "entered",
        // The text is kept as written: the hash is of what was entered.
        source: "line one\n  line two\n",
        dependencies: ["first@1.0.0", "second@2.0.0"],
      });
      expect(mapping.lockfile).toEqual({ filename: "lock", upload: "lock-sha-1" });
      expect(codeFieldsFromMapping(JSON.stringify(mapping))).toMatchObject({
        code_origin: "entered",
        code_source: "line one\n  line two\n",
        code_dependencies: "first@1.0.0\nsecond@2.0.0",
        code_upload: "",
        code_directory: "",
      });
    },
  );
});

function Harness({
  type,
  onFields,
}: {
  type: string;
  onFields: (f: Record<string, string>) => void;
}) {
  const [fields, setFields] = useState<Record<string, string>>({});
  return (
    <CodeSourceFields
      type={type}
      fields={fields}
      setFields={(f) => {
        onFields(f);
        setFields(f);
      }}
    />
  );
}

describe("the code source's fields", () => {
  it("offer Node's runtimes, and Python's entry module only for Python", () => {
    const { unmount } = renderInForm(<Harness type="node" onFields={() => {}} />);
    expect(screen.getByTestId("code-runtime")).toBeInTheDocument();
    expect(screen.queryByTestId("code-entry")).toBeNull();
    unmount();
    renderInForm(<Harness type="python" onFields={() => {}} />);
    expect(screen.queryByTestId("code-runtime")).toBeNull();
    expect(screen.getByTestId("code-entry")).toBeInTheDocument();
  });

  it("offer a Go module and its package, with no runtime to pick", () => {
    renderInForm(<Harness type="go" onFields={() => {}} />);
    expect(screen.queryByTestId("code-runtime")).toBeNull();
    expect(screen.getByTestId("code-origin")).toHaveValue("Go module");
    expect(screen.getByTestId("code-package")).toHaveAttribute(
      "placeholder",
      "github.com/acme/rates",
    );
    expect(screen.getByTestId("code-version")).toHaveAttribute("placeholder", "v1.2.0");
    expect(screen.getByTestId("code-entry")).toHaveAttribute("placeholder", "feeds");
    // The module and the package in it are two things, each named as Go names it.
    expect(screen.getByLabelText(/^Module/)).toBe(screen.getByTestId("code-package"));
    expect(screen.getByLabelText(/^Package/)).toBe(screen.getByTestId("code-entry"));
  });

  it("offer a crate and its crate directory, with no runtime to pick", () => {
    renderInForm(<Harness type="rust" onFields={() => {}} />);
    expect(screen.queryByTestId("code-runtime")).toBeNull();
    expect(screen.getByTestId("code-origin")).toHaveValue("Crate");
    expect(screen.getByTestId("code-package")).toHaveAttribute("placeholder", "acme-rates");
    expect(screen.getByTestId("code-version")).toHaveAttribute("placeholder", "1.2.0");
    expect(screen.getByText("An exact crate version, such as 1.2.0.")).toBeInTheDocument();
    expect(screen.getByTestId("code-entry")).toHaveAttribute("placeholder", "feeds");
    expect(screen.getByLabelText(/^Crate directory/)).toBe(screen.getByTestId("code-entry"));
    // The lockfile Rust installs from is Cargo.lock, and only it is picked.
    expect(screen.getByRole("img", { name: /\(Cargo\.lock\)/ })).toBeInTheDocument();
    expect(document.querySelector('input[type="file"][accept="Cargo.lock"]')).not.toBeNull();
  });

  it("upload the archive and keep its content hash", async () => {
    const seen: Record<string, string>[] = [];
    renderInForm(<Harness type="python" onFields={(f) => seen.push(f)} />);
    fireEvent.click(screen.getByTestId("code-origin"));
    fireEvent.click(await screen.findByRole("option", { name: "Upload" }));
    expect(screen.getByTestId("code-archive")).toBeInTheDocument();
    const file = new File(["x"], "rates.zip", { type: "application/zip" });
    // Mantine keeps the file picker's own input beside the field; the only one shown here.
    const hidden = document.querySelector('input[type="file"]') as HTMLInputElement;
    fireEvent.change(hidden, { target: { files: [file] } });
    await waitFor(() => expect(uploadCodeArchive).toHaveBeenCalledWith("acme", file));
    await waitFor(() =>
      expect(seen.at(-1)).toMatchObject({
        code_upload: "code-hash-1",
        code_upload_filename: "rates.zip",
      }),
    );
  });

  it("pick the org secrets the code may read", async () => {
    const seen: Record<string, string>[] = [];
    renderInForm(<Harness type="python" onFields={(f) => seen.push(f)} />);
    await waitFor(() => expect(fetchSecrets).toHaveBeenCalledWith("acme", "org"));
    // Mantine MultiSelect in jsdom: floating-ui hides the detached dropdown (all rects are 0), so
    // the option is found through the input's aria-controls listbox with hidden: true.
    const picker = screen.getByTestId("code-secrets");
    fireEvent.click(picker);
    await waitFor(() => {
      if (!picker.getAttribute("aria-controls")) throw new Error("dropdown not open");
    });
    const listbox = document.getElementById(picker.getAttribute("aria-controls") as string);
    fireEvent.click(
      await within(listbox as HTMLElement).findByRole("option", {
        name: "openrouter",
        hidden: true,
      }),
    );
    await waitFor(() =>
      expect(seen.at(-1)).toMatchObject({
        code_secrets: JSON.stringify({ openrouter: null }),
      }),
    );
  });

  it.each(["git", "upload"])("offers the lockfile beside %s code too", async (origin) => {
    renderInForm(<Harness type="python" onFields={() => {}} />);
    const picker = screen.getByTestId("code-origin");
    fireEvent.click(picker);
    const listbox = document.getElementById(picker.getAttribute("aria-controls") as string);
    const name = origin === "git" ? "Git repository" : "Upload";
    fireEvent.click(
      await within(listbox as HTMLElement).findByRole("option", {
        name: new RegExp(name, "i"),
        hidden: true,
      }),
    );
    await waitFor(() =>
      expect(
        screen.getByTestId(origin === "git" ? "code-repository" : "code-archive"),
      ).toBeInTheDocument(),
    );
    expect(screen.getByTestId("code-lockfile")).toBeInTheDocument();
  });

  it("upload a lockfile beside a package", async () => {
    const seen: Record<string, string>[] = [];
    renderInForm(<Harness type="node" onFields={(f) => seen.push(f)} />);
    expect(screen.getByTestId("code-lockfile")).toBeInTheDocument();
    const file = new File(["{}"], "package-lock.json", { type: "application/json" });
    const hidden = document.querySelector('input[type="file"]') as HTMLInputElement;
    fireEvent.change(hidden, { target: { files: [file] } });
    await waitFor(() => expect(uploadLockfile).toHaveBeenCalledWith("acme", file));
    await waitFor(() =>
      expect(seen.at(-1)).toMatchObject({
        lockfile_upload: "lock-sha-1",
        lockfile_filename: "package-lock.json",
      }),
    );
  });

  it.each([
    ["python", "python", "httpx==0.27.0"],
    ["node", "javascript", "@acme/rates@1.2.0"],
    ["go", "go", "github.com/acme/rates v1.2.0"],
    ["rust", "rust", "serde@1.0.200"],
  ])(
    "offer Enter it here for %s: the code editor in its language and a dependency list",
    async (type, language, placeholder) => {
      const seen: Record<string, string>[] = [];
      renderInForm(<Harness type={type} onFields={(f) => seen.push(f)} />);
      expect(screen.queryByTestId("code-source")).toBeNull();
      fireEvent.click(screen.getByTestId("code-origin"));
      fireEvent.click(await screen.findByRole("option", { name: "Enter it here" }));
      await waitFor(() => expect(screen.getByTestId("code-source")).toBeInTheDocument());
      // The app's code editor, highlighting the source's language, which Polly reads and fills.
      const view = editorOf("code-source");
      expect(languageOf(view)).toBe(language);
      expect(view.contentDOM.getAttribute("data-code-field")).toBe(language);
      expect(screen.queryByTestId("code-package")).toBeNull();
      typeInto(view, "the code\n");
      await waitFor(() =>
        expect(seen.at(-1)).toMatchObject({ code_origin: "entered", code_source: "the code\n" }),
      );
      const deps = screen.getByTestId("code-dependencies");
      expect(deps).toHaveAttribute("placeholder", placeholder);
      fireEvent.change(deps, { target: { value: placeholder } });
      expect(seen.at(-1)).toMatchObject({
        code_source: "the code\n",
        code_dependencies: placeholder,
      });
      // A lockfile is given beside entered code as beside any other.
      expect(screen.getByTestId("code-lockfile")).toBeInTheDocument();
    },
  );
});
