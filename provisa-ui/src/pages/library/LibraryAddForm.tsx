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
// it holds a document; it exists at once and is scanned in the background. (Amended 2026-12-18:)
// the Folder import is the Crawler: it starts from a folder's address with its own sign-in and
// follows the links in its documents to a depth, on allowed schemes and hosts. (Maintainer
// 2026-12-19:) the address is the one field; a saved files connection is a secondary choice that
// lends its sign-in, and the address is then read inside that connection's folder.

import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Checkbox, FileInput, NumberInput, SegmentedControl, TextInput } from "@mantine/core";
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
import { FormChecks, FormField, FormFooter, FormLayout } from "../../components/form/FormLayout";
import { ACCEPT, useReaderOptions } from "./libraryParts";
import {
  crawlSignIn,
  FOLLOW_SCHEMES,
  MAX_DEPTH,
  NO_SIGN_IN,
  rootInConnection,
  signInKind,
  uriRefusal,
  type UriRefusal,
} from "./crawl";
import { CrawlSignInFields } from "./CrawlSignInFields";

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
  // A saved files connection lends the crawl its sign-in; off, the address signs in on its own.
  const [useConnection, setUseConnection] = useState(false);
  const [uri, setUri] = useState("");
  const [uriProblem, setUriProblem] = useState<UriRefusal | null>(null);
  const [signIn, setSignIn] = useState(NO_SIGN_IN);
  const [depth, setDepth] = useState<number>(0);
  const [followSchemes, setFollowSchemes] = useState<string[]>([]);
  const [followHosts, setFollowHosts] = useState("");
  const [sourceId, setSourceId] = useState<string | null>(null);
  const [repository, setRepository] = useState("");
  const [ref, setRef] = useState("");
  const [token, setToken] = useState("");
  const [glob, setGlob] = useState("");
  // The server's default excluded directories, shown to be changed; null until edited.
  const [excludedEdit, setExcluded] = useState<string[] | null>(null);
  const excluded = excludedEdit ?? defaults?.exclude_dirs ?? [];
  const [readers, setReaders] = useState<string[]>([]);
  const [problem, setProblem] = useState("");
  const connections = sources.filter((s) => FILES_TYPES.has(s.type) && !s.isSystem);
  const filesSources = connections.map((s) => ({ value: s.id, label: s.id }));
  const fromUri = mode === "folder" && !useConnection;
  const fromConnection = mode === "folder" && useConnection;
  const connection = connections.find((s) => s.id === sourceId);
  const signsIn = signInKind(uri);
  const uriError = (refusal: UriRefusal) =>
    t(`referenceLibrary.${refusal.key}`, { scheme: refusal.scheme, folder: refusal.folder });
  // The folder inside the chosen connection that the address names. A connection with no path
  // reads from "" as the server does (reference_library_router: `source["path"] or ""`).
  const connectionRoot = () => rootInConnection(uri, connection?.path ?? "");

  const missing = (): string => {
    if (mode === "file" && file === null) return t("referenceLibrary.fileRequired");
    if (mode === "url" && !url.trim()) return t("referenceLibrary.urlRequired");
    if (fromUri) {
      if (!uri.trim()) return t("referenceLibrary.uriRequired");
      const refusal = uriRefusal(uri);
      if (refusal) return uriError(refusal);
      const signed = crawlSignIn(signsIn, signIn);
      if ("missing" in signed) return t(`referenceLibrary.${signed.missing}`);
    }
    if (fromConnection) {
      if (!sourceId) return t("referenceLibrary.sourceRequired");
      const inside = connectionRoot();
      if ("refusal" in inside) return uriError(inside.refusal);
    }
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
    // Left as the server's defaults, depth and the followed schemes and hosts are not sent; at
    // depth 0 no link is followed, so neither is asked for.
    const follow =
      depth > 0
        ? {
            depth,
            ...(followSchemes.length > 0 ? { follow_schemes: followSchemes } : {}),
            ...(followHosts.trim() ? { follow_host_pattern: followHosts.trim() } : {}),
          }
        : {};
    try {
      if (fromUri) {
        const signed = crawlSignIn(signsIn, signIn);
        if ("missing" in signed) throw new Error(t(`referenceLibrary.${signed.missing}`));
        onAddedCollection(
          await addLibraryCollection({
            kind: "folder",
            uri: uri.trim(),
            ...(signed.signIn ? { sign_in: signed.signIn } : {}),
            ...follow,
            ...chosen,
          }),
        );
      } else if (fromConnection && sourceId) {
        const inside = connectionRoot();
        if ("refusal" in inside) throw new Error(uriError(inside.refusal));
        onAddedCollection(
          await addLibraryCollection({
            kind: "folder",
            source_id: sourceId,
            root: inside.root,
            ...follow,
            ...chosen,
          }),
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
            { value: "folder", label: t("referenceLibrary.byCrawler") },
            { value: "github", label: t("referenceLibrary.byRepository") },
          ]}
        />
      </FormField>
      {mode === "folder" && (
        <>
          <FormField
            docs="admin/#tags-library-sections-and-objects"
            help={t(
              useConnection ? "referenceLibrary.uriConnectionHelp" : "referenceLibrary.uriHelp",
            )}
            size="long"
          >
            <TextInput
              label={t("referenceLibrary.fieldUri")}
              data-testid="reflib-add-uri"
              required={!useConnection}
              placeholder={useConnection ? "policies" : "s3://bucket/docs/"}
              value={uri}
              onChange={(e) => {
                setUri(e.currentTarget.value);
                setUriProblem(null);
              }}
              onBlur={() => setUriProblem(fromUri && uri.trim() ? uriRefusal(uri) : null)}
              error={uriProblem ? uriError(uriProblem) : undefined}
              autoComplete="off"
              spellCheck={false}
            />
          </FormField>
          <FormChecks>
            <FormField
              docs="admin/#tags-library-sections-and-objects"
              help={t("referenceLibrary.useConnectionHelp")}
              size="medium"
            >
              <Checkbox
                label={t("referenceLibrary.useConnection")}
                data-testid="reflib-add-use-connection"
                checked={useConnection}
                onChange={(e) => {
                  setUseConnection(e.currentTarget.checked);
                  setUriProblem(null);
                }}
              />
            </FormField>
          </FormChecks>
          {useConnection ? (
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
          ) : (
            <CrawlSignInFields kind={signsIn} fields={signIn} setFields={setSignIn} />
          )}
        </>
      )}
      {mode === "folder" && (
        <>
          <FormField
            docs="admin/#tags-library-sections-and-objects"
            help={t("referenceLibrary.depthHelp", { max: MAX_DEPTH })}
            size="short"
          >
            <NumberInput
              label={t("referenceLibrary.fieldDepth")}
              data-testid="reflib-add-depth"
              min={0}
              max={MAX_DEPTH}
              allowDecimal={false}
              allowNegative={false}
              clampBehavior="strict"
              value={depth}
              onChange={(v) => setDepth(typeof v === "number" ? v : 0)}
            />
          </FormField>
          {depth > 0 && (
            <>
              <FormField
                docs="admin/#tags-library-sections-and-objects"
                help={t("referenceLibrary.followSchemesHelp")}
                size="medium"
              >
                <MultiSelect
                  label={t("referenceLibrary.fieldFollowSchemes")}
                  data-testid="reflib-add-follow-schemes"
                  data={[...FOLLOW_SCHEMES]}
                  value={followSchemes}
                  onChange={setFollowSchemes}
                />
              </FormField>
              <FormField
                docs="admin/#tags-library-sections-and-objects"
                help={t("referenceLibrary.followHostsHelp")}
                size="long"
              >
                <TextInput
                  label={t("referenceLibrary.fieldFollowHosts")}
                  data-testid="reflib-add-follow-hosts"
                  styles={{ input: { fontFamily: "var(--mantine-font-family-monospace)" } }}
                  value={followHosts}
                  onChange={(e) => setFollowHosts(e.currentTarget.value)}
                />
              </FormField>
            </>
          )}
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
