// Copyright (c) 2026 Kenneth Stott
// Canary: 2f90d4b7-6e1c-4a35-9c78-b4a1e3d5f062
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2185: adding a document is one step, a file or a URL and its readers. The document exists at
// once, and is read and indexed in the background.
// REQ-2389: or a folder (a root under a files source and a glob) or a GitHub repository, each file
// it holds a document; it exists at once and is scanned in the background.

import { useState } from "react";
import { useTranslation } from "react-i18next";
import { FileInput, SegmentedControl, TextInput } from "@mantine/core";
import { DataMultiSelect as MultiSelect, Select, TagsInput } from "../../components/Select";
import {
  addLibraryCollection,
  addLibraryDocument,
  type CollectionDefaults,
  type LibraryCollection,
  type LibraryDocument,
} from "../../api/referenceLibrary";
import { useSources } from "../../hooks/useAdminQueries";
import { scopeChange } from "../../components/admin/referenceScope";
import { FormField, FormFooter, FormLayout } from "../../components/form/FormLayout";
import { ACCEPT, useReaderOptions } from "./libraryParts";

type Mode = "file" | "url" | "folder" | "github";

/** A GitHub repository's address begins so; the form's placeholder and help show it. */
const GITHUB = "https://github.com/";

/** The source types a folder is read through (REQ-2389). */
const FILES_TYPES = new Set(["files", "csv", "parquet"]);

export function LibraryAddForm({
  defaults,
  onAdded,
  onAddedCollection,
  onCancel,
}: {
  /** What a folder or repository is read with unless changed; null until read. */
  defaults: CollectionDefaults | null;
  onAdded: (d: LibraryDocument) => void;
  onAddedCollection: (c: LibraryCollection) => void;
  onCancel: () => void;
}) {
  const { t } = useTranslation();
  const { options, error: optionsError } = useReaderOptions();
  const { sources } = useSources();
  const [mode, setMode] = useState<Mode>("file");
  const [file, setFile] = useState<File | null>(null);
  const [url, setUrl] = useState("");
  const [sourceId, setSourceId] = useState<string | null>(null);
  const [root, setRoot] = useState("");
  const [repository, setRepository] = useState("");
  const [ref, setRef] = useState("");
  const [token, setToken] = useState("");
  const [glob, setGlob] = useState("");
  // The server's default excluded directories, shown to be changed; null until edited.
  const [excludedEdit, setExcluded] = useState<string[] | null>(null);
  const excluded = excludedEdit ?? defaults?.exclude_dirs ?? [];
  const [readers, setReaders] = useState<string[]>([]);
  const [problem, setProblem] = useState("");
  const filesSources = sources
    .filter((s) => FILES_TYPES.has(s.type) && !s.isSystem)
    .map((s) => ({ value: s.id, label: s.id }));

  const missing = (): string => {
    if (mode === "file" && file === null) return t("referenceLibrary.fileRequired");
    if (mode === "url" && !url.trim()) return t("referenceLibrary.urlRequired");
    if (mode === "folder" && !sourceId) return t("referenceLibrary.sourceRequired");
    if (mode === "github" && !repository.trim()) return t("referenceLibrary.repositoryRequired");
    if (readers.length === 0) return t("referenceLibrary.domainsRequired");
    return "";
  };

  const save = async () => {
    const lacking = missing();
    setProblem(lacking);
    if (lacking) return;
    const chosen = {
      ...(glob.trim() ? { glob: glob.trim() } : {}),
      ...(excludedEdit !== null ? { exclude_dirs: excludedEdit } : {}),
      domains: readers,
    };
    try {
      if (mode === "folder" && sourceId) {
        onAddedCollection(
          await addLibraryCollection({ kind: "folder", source_id: sourceId, root, ...chosen }),
        );
      } else if (mode === "github") {
        onAddedCollection(
          await addLibraryCollection({
            kind: "github",
            repository: repository.trim(),
            ...(ref.trim() ? { ref: ref.trim() } : {}),
            ...(token.trim() ? { token: token.trim() } : {}),
            ...chosen,
          }),
        );
      } else {
        onAdded(
          await addLibraryDocument(
            mode === "file" && file
              ? { file, domains: readers }
              : { url: url.trim(), domains: readers },
          ),
        );
      }
    } catch (e) {
      setProblem(e instanceof Error ? e.message : String(e));
    }
  };

  const many = mode === "folder" || mode === "github";

  return (
    <FormLayout>
      <FormFooter
        panel
        onSave={save}
        onCancel={onCancel}
        problem={problem || undefined}
        saveProps={{ "data-testid": "reflib-add-save" }}
        cancelProps={{ "data-testid": "reflib-add-cancel" }}
      />
      <FormField size="full">
        <SegmentedControl
          data-testid="reflib-add-mode"
          value={mode}
          onChange={(v) => setMode(v as Mode)}
          data={[
            { value: "file", label: t("referenceLibrary.byFile") },
            { value: "url", label: t("referenceLibrary.byUrl") },
            { value: "folder", label: t("referenceLibrary.byFolder") },
            { value: "github", label: t("referenceLibrary.byRepository") },
          ]}
        />
      </FormField>
      {mode === "folder" && (
        <>
          <FormField
            docs="admin/#tags-library-sections-and-objects"
            help={t("referenceLibrary.sourceHelp")}
            size="medium"
          >
            <Select
              label={t("referenceLibrary.fieldFilesSource")}
              data-testid="reflib-add-source"
              required
              data={filesSources}
              value={sourceId}
              onChange={setSourceId}
              searchable
            />
          </FormField>
          <FormField
            docs="admin/#tags-library-sections-and-objects"
            help={t("referenceLibrary.rootHelp")}
            size="long"
          >
            <TextInput
              label={t("referenceLibrary.fieldRoot")}
              data-testid="reflib-add-root"
              value={root}
              onChange={(e) => setRoot(e.currentTarget.value)}
            />
          </FormField>
        </>
      )}
      {mode === "github" && (
        <>
          <FormField
            docs="admin/#tags-library-sections-and-objects"
            help={t("referenceLibrary.repositoryHelp", { address: `${GITHUB}<owner>/<name>` })}
            size="long"
          >
            <TextInput
              label={t("referenceLibrary.fieldRepository")}
              data-testid="reflib-add-repository"
              required
              placeholder={GITHUB}
              value={repository}
              onChange={(e) => setRepository(e.currentTarget.value)}
            />
          </FormField>
          <FormField
            docs="admin/#tags-library-sections-and-objects"
            help={t("referenceLibrary.refHelp")}
            size="medium"
          >
            <TextInput
              label={t("referenceLibrary.fieldRef")}
              data-testid="reflib-add-ref"
              value={ref}
              onChange={(e) => setRef(e.currentTarget.value)}
            />
          </FormField>
          <FormField
            docs="admin/#tags-library-sections-and-objects"
            help={t("referenceLibrary.tokenHelp")}
            size="medium"
          >
            <TextInput
              label={t("referenceLibrary.fieldToken")}
              data-testid="reflib-add-token"
              placeholder="${secret:GITHUB_TOKEN}"
              value={token}
              onChange={(e) => setToken(e.currentTarget.value)}
            />
          </FormField>
        </>
      )}
      {many && (
        <>
          <FormField
            docs="admin/#tags-library-sections-and-objects"
            help={t("referenceLibrary.globHelp")}
            size="medium"
          >
            <TextInput
              label={t("referenceLibrary.fieldGlob")}
              data-testid="reflib-add-glob"
              placeholder={defaults?.glob}
              value={glob}
              onChange={(e) => setGlob(e.currentTarget.value)}
            />
          </FormField>
          <FormField
            docs="admin/#tags-library-sections-and-objects"
            help={t("referenceLibrary.excludeDirsHelp")}
            size="long"
          >
            <TagsInput
              label={t("referenceLibrary.fieldExcludeDirs")}
              data-testid="reflib-add-exclude"
              value={excluded}
              onChange={setExcluded}
            />
          </FormField>
        </>
      )}
      {mode === "file" ? (
        <FormField
          docs="admin/#tags-library-sections-and-objects"
          help={t("referenceLibrary.fileHelp")}
          size="long"
        >
          <FileInput
            label={t("referenceLibrary.file")}
            data-testid="reflib-add-file"
            required
            accept={ACCEPT}
            value={file}
            onChange={setFile}
            clearable
          />
        </FormField>
      ) : mode === "url" ? (
        <FormField
          docs="admin/#tags-library-sections-and-objects"
          help={t("referenceLibrary.urlBackgroundHelp")}
          size="long"
        >
          <TextInput
            label={t("referenceLibrary.url")}
            data-testid="reflib-add-url"
            required
            placeholder="https://"
            value={url}
            onChange={(e) => setUrl(e.currentTarget.value)}
          />
        </FormField>
      ) : null}
      <FormField
        docs="admin/#tags-library-sections-and-objects"
        help={t("referenceLibrary.readersHelp")}
        size="long"
      >
        <MultiSelect
          label={t("referenceLibrary.fieldReaders")}
          data-testid="reflib-add-domains"
          required
          data={options}
          error={optionsError || undefined}
          value={readers}
          onChange={(v) => setReaders(scopeChange(readers, v))}
          searchable
        />
      </FormField>
    </FormLayout>
  );
}
