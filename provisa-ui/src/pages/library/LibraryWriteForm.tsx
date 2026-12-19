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
// a written one again indexes it again. The form stays open on the saved document, where its tags
// are put; an uploaded or fetched document is never opened here. A written document's Duplicate
// opens it as a new one, its Markdown and readers copied and its title marked a copy.
// (Amended 2026-12-19.) A folder's Markdown file on a mount Provisa writes to opens here too, as
// its mount holds it now; saving writes it back, and a file changed at its source since it was
// opened is refused by name rather than overwritten.
// (Amended 2026-12-19, maintainer.) The form is inline in the Library's panel, not a dialog: a
// document's Edit turns its Overview into this form, and Write document opens it in the add panel.
// Save and Cancel are the panel head's; the submit shortcut saves and Escape leaves. The editor and
// the preview fill the panel's height and grow with it: side by side when the panel is wide (an
// expanded panel always is), on Write and Preview tabs when it is narrow. Leaving with changes that
// are not saved asks first (usePanelDirty).

// Requirements: REQ-2185

import {
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type KeyboardEvent,
  type ReactNode,
} from "react";
import { useTranslation } from "react-i18next";
import { Box, Tabs, Text, TextInput } from "@mantine/core";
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
import { PanelBody } from "../../components/list/PanelBody";
import { useLeaveGuard, usePanelDirty } from "../../components/list/panelLeave";
import { IS_MAC } from "../../components/modal/modalKeys";
import { useReaderOptions } from "./libraryParts";
import "./LibraryWrite.css";

const MARKDOWN_COMPONENTS = { a: MarkdownLink };

/**
 * The narrowest the Markdown area is laid out side by side at. An expanded panel has the whole row,
 * which is at least SplitPane's SIDE_BY_SIDE_MIN (900px) wide whenever it can be expanded, so it is
 * always wider than this: expanded, the two are always side by side.
 */
const SIDE_BY_SIDE_MIN = 720;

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

const sameDraft = (a: Draft, b: Draft) =>
  a.title === b.title && a.markdown === b.markdown && sameDomains(a.domains, b.domains);

/** Whether the element is wide enough for two panes: measured on every resize. An element that
 * reports no width has not been laid out (a test's document): side by side. */
function useSideBySide() {
  const ref = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(0);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const measure = () => setWidth(el.getBoundingClientRect().width);
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);
  return { ref, wide: width === 0 || width >= SIDE_BY_SIDE_MIN };
}

/** The Markdown as it reads. */
function Preview({ markdown }: { markdown: string }) {
  const { t } = useTranslation();
  return (
    <Box className="reflib-write__preview" data-testid="reflib-write-preview">
      {markdown.trim() ? (
        <ReactMarkdown remarkPlugins={[remarkGfm]} components={MARKDOWN_COMPONENTS}>
          {markdown}
        </ReactMarkdown>
      ) : (
        <Text size="sm" c="dimmed">
          {t("referenceLibrary.writePreviewEmpty")}
        </Text>
      )}
    </Box>
  );
}

/**
 * The Markdown field: the editor and its preview, side by side when there is room, else on Write
 * and Preview tabs. Its label, required mark and help naming are the field's (FormField puts them
 * on its one control), and go on the editor.
 */
function MarkdownWriter({
  label,
  required,
  withAsterisk,
  value,
  onChange,
  "aria-labelledby": labelledBy,
  "aria-description": description,
}: {
  label: ReactNode;
  required?: boolean;
  withAsterisk?: boolean;
  value: string;
  onChange: (markdown: string) => void;
  "aria-labelledby"?: string;
  "aria-description"?: string;
}) {
  const { t } = useTranslation();
  const { ref, wide } = useSideBySide();
  const [pane, setPane] = useState<string>("write");
  const editor = (
    <CodeEditorField
      label={label}
      aria-labelledby={labelledBy}
      aria-description={description}
      language="markdown"
      required={required}
      withAsterisk={withAsterisk}
      fill
      value={value}
      onChange={onChange}
      data-testid="reflib-write-markdown"
    />
  );
  return (
    <div ref={ref} className="reflib-write__text-area" data-testid="reflib-write-text">
      {wide ? (
        <div className="reflib-write__panes" data-testid="reflib-write-panes">
          <div className="reflib-write__pane">{editor}</div>
          <div className="reflib-write__pane">
            <Text size="sm" fw={500}>
              {t("referenceLibrary.writePreview")}
            </Text>
            <Preview markdown={value} />
          </div>
        </div>
      ) : (
        <Tabs
          value={pane}
          onChange={(next) => next !== null && setPane(next)}
          className="reflib-fill"
          data-testid="reflib-write-tabs"
        >
          <Tabs.List>
            <Tabs.Tab value="write">{t("referenceLibrary.writeTab")}</Tabs.Tab>
            <Tabs.Tab value="preview">{t("referenceLibrary.writePreview")}</Tabs.Tab>
          </Tabs.List>
          <Tabs.Panel value="write" pt="xs" className="reflib-fill">
            {editor}
          </Tabs.Panel>
          <Tabs.Panel value="preview" pt="xs" className="reflib-fill">
            <Preview markdown={value} />
          </Tabs.Panel>
        </Tabs>
      )}
    </div>
  );
}

export function LibraryWriteForm({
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
  /** Leaves the form: its Cancel, or Escape once any changes are let go. */
  onClose: () => void;
}) {
  const { t } = useTranslation();
  // The document being written: none until a new one is first saved.
  const [current, setCurrent] = useState<LibraryDocument | null>(doc);
  // What the document holds as last read or saved; null while a written one is being read. Read
  // once, when the form opens: a save hands the page the saved document, which comes back here as
  // a new `doc` and must not read it again over the edit.
  const sourceId = (doc ?? copyOf)?.id ?? null;
  const editsDoc = doc !== null;
  const [held, setHeld] = useState<Draft | null>(sourceId === null ? EMPTY : null);
  const [draft, setDraft] = useState<Draft>(EMPTY);
  // A folder's file: the stamp it was opened (or last saved) at, which its save is compared with.
  const [stamp, setStamp] = useState<string | null>(null);
  const [problem, setProblem] = useState("");
  const { options, error: optionsError } = useReaderOptions(held?.domains);
  const leave = useLeaveGuard();
  usePanelDirty(
    held !== null && !sameDraft(draft, held),
    current?.title ?? t("referenceLibrary.writeNewWhat"),
  );

  useEffect(() => {
    if (sourceId === null) return;
    let live = true;
    Promise.all([fetchLibraryDocument(sourceId), fetchLibraryMarkdown(sourceId)]).then(
      ([d, opened]) => {
        if (!live) return;
        if (!opened.editable) {
          setProblem(opened.reason);
          return;
        }
        const read = { title: d.title, markdown: opened.markdown, domains: d.domains };
        setHeld(read);
        setStamp(editsDoc ? opened.stamp : null);
        setDraft(editsDoc ? read : { ...read, title: `${read.title}-copy` });
      },
      (e: unknown) => live && setProblem(message(e)),
    );
    return () => {
      live = false;
    };
  }, [sourceId, editsDoc]);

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
      setDraft((d) => ({ ...d, title }));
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

  // REQ-2369's keys, as the dialog this form replaced had them: the submit shortcut saves from
  // anywhere in the form, the editor included (taken before the editor's own Mod-Enter); Escape
  // leaves, asking first when something is not saved, unless a picker used it to close itself.
  const onKeyDownCapture = (e: KeyboardEvent<HTMLDivElement>) => {
    if (e.key !== "Enter" || e.repeat || !(IS_MAC ? e.metaKey : e.ctrlKey)) return;
    e.preventDefault();
    e.stopPropagation();
    if (!loading) void save();
  };
  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    if (e.key !== "Escape" || e.defaultPrevented) return;
    // The panel's own Escape would close the whole panel: here it leaves the form only.
    e.stopPropagation();
    leave(onClose);
  };

  return (
    <PanelBody
      className="reflib-write reflib-fill"
      data-testid="reflib-write-form"
      onKeyDownCapture={onKeyDownCapture}
      onKeyDown={onKeyDown}
    >
      <FormLayout>
        <FormFooter
          panel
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
          </>
        )}
      </FormLayout>
      {!loading && (
        <FormLayout className="reflib-write__text">
          <FormField
            docs="admin/#tags-library-sections-and-objects"
            help={t("referenceLibrary.writeMarkdownHelp")}
            size="full"
          >
            <MarkdownWriter
              label={t("referenceLibrary.fieldMarkdown")}
              required
              value={draft.markdown}
              onChange={(markdown) => setDraft((d) => ({ ...d, markdown }))}
            />
          </FormField>
        </FormLayout>
      )}
    </PanelBody>
  );
}
