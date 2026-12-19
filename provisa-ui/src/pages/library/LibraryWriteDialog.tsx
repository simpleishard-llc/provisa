// Copyright (c) 2026 Kenneth Stott
// Canary: 5e8b2d14-7c3f-4a96-b0e1-d2f4a6c8e193
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2185 (amended 2026-12-18): a document written in Provisa. The app's code editor in Markdown
// mode with the rendered preview beside it, under the document's title, domains and tags. Saving a
// new one adds a kept document as its Markdown (read and indexed like an uploaded .md file); saving
// a written one again indexes it again. The dialog stays open on the saved document, where its tags
// are put; an uploaded or fetched document is never opened here. A written document's Duplicate
// opens it as a new one, its Markdown and readers copied and its title marked a copy.
// (Amended 2026-12-19.) A folder's Markdown file on a mount Provisa writes to opens here too, as
// its mount holds it now; saving writes it back, and a file changed at its source since it was
// opened is refused by name rather than overwritten.

// Requirements: REQ-2185

import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Box, SimpleGrid, Text, TextInput } from "@mantine/core";
import { notifications } from "@mantine/notifications";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import {
  addLibraryDocument,
  fetchLibraryDocument,
  fetchLibraryMarkdown,
  renameLibraryDocument,
  saveLibraryMarkdown,
  setLibraryDomains,
  type LibraryDocument,
} from "../../api/referenceLibrary";
import { CodeEditorField } from "../../components/CodeEditorField";
import { MarkdownLink } from "../../components/DocsLink";
import { scopeChange } from "../../components/admin/referenceScope";
import { DataMultiSelect as MultiSelect } from "../../components/Select";
import { TagControl } from "../../components/TagControl";
import { FormField, FormFooter, FormLayout } from "../../components/form/FormLayout";
import { ModalLayout } from "../../components/modal/ModalLayout";
import { useReaderOptions } from "./libraryParts";

const MARKDOWN_COMPONENTS = { a: MarkdownLink };

/** The text a written document was opened with, and what its fields hold now. */
interface Draft {
  title: string;
  markdown: string;
  domains: string[];
}

const EMPTY: Draft = { title: "", markdown: "", domains: [] };

function message(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

const sameDomains = (a: readonly string[], b: readonly string[]) =>
  a.length === b.length && [...a].sort().join("\n") === [...b].sort().join("\n");

export function LibraryWriteDialog({
  doc,
  copyOf = null,
  onSaved,
  onClose,
}: {
  /** The written document to edit; null writes a new one. */
  doc: LibraryDocument | null;
  /** With `doc` null: the written document a new one is copied from (its panel's Duplicate). */
  copyOf?: LibraryDocument | null;
  onSaved: (d: LibraryDocument) => void;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  // The document being written: none until a new one is first saved.
  const [current, setCurrent] = useState<LibraryDocument | null>(doc);
  // What the document holds as last read or saved; null while a written one is being read.
  const source = doc ?? copyOf;
  const [held, setHeld] = useState<Draft | null>(source === null ? EMPTY : null);
  const [draft, setDraft] = useState<Draft>(EMPTY);
  // A folder's file: the stamp it was opened (or last saved) at, which its save is compared with.
  const [stamp, setStamp] = useState<string | null>(null);
  const [problem, setProblem] = useState("");
  const { options, error: optionsError } = useReaderOptions(held?.domains);

  useEffect(() => {
    if (source === null) return;
    let live = true;
    Promise.all([fetchLibraryDocument(source.id), fetchLibraryMarkdown(source.id)]).then(
      ([d, opened]) => {
        if (!live) return;
        if (!opened.editable) {
          setProblem(opened.reason);
          return;
        }
        const read = { title: d.title, markdown: opened.markdown, domains: d.domains };
        setHeld(read);
        setStamp(doc === null ? null : opened.stamp);
        setDraft(doc === null ? { ...read, title: `${read.title}-copy` } : read);
      },
      (e: unknown) => live && setProblem(message(e)),
    );
    return () => {
      live = false;
    };
  }, [source, doc]);

  const missing = (): string => {
    if (!draft.title.trim()) return t("referenceLibrary.writeTitleRequired");
    if (!draft.markdown.trim()) return t("referenceLibrary.writeMarkdownRequired");
    if (draft.domains.length === 0) return t("referenceLibrary.domainsRequired");
    return "";
  };

  const save = async () => {
    const lacking = missing();
    setProblem(lacking);
    if (lacking || held === null) return;
    const title = draft.title.trim();
    try {
      let saved: LibraryDocument;
      if (current === null) {
        saved = await addLibraryDocument({
          markdown: draft.markdown,
          title,
          domains: draft.domains,
        });
      } else {
        saved = current;
        if (title !== held.title) saved = await renameLibraryDocument(current.id, title);
        if (!sameDomains(draft.domains, held.domains))
          saved = await setLibraryDomains(current.id, draft.domains);
        if (draft.markdown !== held.markdown) {
          const written = await saveLibraryMarkdown(current.id, draft.markdown, stamp);
          setStamp(written.stamp);
          saved = written;
        }
      }
      setCurrent(saved);
      setHeld({ ...draft, title });
      onSaved(saved);
      notifications.show({
        color: "green",
        message: t("referenceLibrary.writeSaved", { title: saved.title }),
      });
    } catch (e) {
      setProblem(message(e));
    }
  };

  const loading = held === null;
  return (
    <ModalLayout
      opened
      onClose={onClose}
      size="90%"
      title={
        current === null
          ? t("referenceLibrary.writeDialogTitle")
          : t("referenceLibrary.editDialogTitle", { title: current.title })
      }
      data-testid="reflib-write-dialog"
    >
      <FormLayout>
        <FormFooter
          onSave={save}
          onCancel={onClose}
          problem={problem || undefined}
          saveProps={{ "data-testid": "reflib-write-save", disabled: loading }}
          cancelProps={{ "data-testid": "reflib-write-cancel" }}
        />
        {loading ? (
          <FormField size="long">
            <Text size="sm" c="dimmed" data-testid="reflib-write-loading">
              {t("referenceLibrary.writeLoading")}
            </Text>
          </FormField>
        ) : (
          <>
            <FormField
              docs="admin/#tags-library-sections-and-objects"
              help={t("referenceLibrary.writeTitleHelp")}
              size="long"
            >
              <TextInput
                label={t("referenceLibrary.fieldTitle")}
                data-testid="reflib-write-title"
                required
                value={draft.title}
                onChange={(e) => {
                  const title = e.currentTarget.value;
                  setDraft((d) => ({ ...d, title }));
                }}
              />
            </FormField>
            <FormField
              docs="admin/#tags-library-sections-and-objects"
              help={t("referenceLibrary.readersHelp")}
              size="long"
            >
              <MultiSelect
                label={t("referenceLibrary.fieldReaders")}
                data-testid="reflib-write-domains"
                required
                data={options}
                error={optionsError || undefined}
                value={draft.domains}
                onChange={(v) => setDraft((d) => ({ ...d, domains: scopeChange(d.domains, v) }))}
                searchable
              />
            </FormField>
            <FormField
              docs="admin/#tags-library-sections-and-objects"
              help={t("referenceLibrary.writeTagsHelp")}
              size="long"
            >
              <Box>
                <Text size="sm" fw={500}>
                  {t("referenceLibrary.fieldTags")}
                </Text>
                {current === null ? (
                  <Text size="sm" c="dimmed" data-testid="reflib-write-tags-after-save">
                    {t("referenceLibrary.writeTagsAfterSave")}
                  </Text>
                ) : (
                  <TagControl objectType="document" documentId={current.id} />
                )}
              </Box>
            </FormField>
            <FormField
              docs="admin/#tags-library-sections-and-objects"
              help={t("referenceLibrary.writeMarkdownHelp")}
              size="full"
            >
              <SimpleGrid cols={2} spacing="md" data-testid="reflib-write-panes">
                <CodeEditorField
                  label={t("referenceLibrary.fieldMarkdown")}
                  language="markdown"
                  required
                  value={draft.markdown}
                  onChange={(markdown) => setDraft((d) => ({ ...d, markdown }))}
                  data-testid="reflib-write-markdown"
                />
                <Box>
                  <Text size="sm" fw={500}>
                    {t("referenceLibrary.writePreview")}
                  </Text>
                  <Box
                    className="reflib-write-preview"
                    data-testid="reflib-write-preview"
                    style={{
                      border: "1px solid var(--mantine-color-default-border)",
                      borderRadius: "var(--mantine-radius-sm)",
                      padding: "var(--mantine-spacing-sm)",
                      minHeight: "9rem",
                      maxHeight: "36rem",
                      overflow: "auto",
                    }}
                  >
                    {draft.markdown.trim() ? (
                      <ReactMarkdown remarkPlugins={[remarkGfm]} components={MARKDOWN_COMPONENTS}>
                        {draft.markdown}
                      </ReactMarkdown>
                    ) : (
                      <Text size="sm" c="dimmed">
                        {t("referenceLibrary.writePreviewEmpty")}
                      </Text>
                    )}
                  </Box>
                </Box>
              </SimpleGrid>
            </FormField>
          </>
        )}
      </FormLayout>
    </ModalLayout>
  );
}
