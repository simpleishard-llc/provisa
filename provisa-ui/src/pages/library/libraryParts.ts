// Copyright (c) 2026 Kenneth Stott
// Canary: 4c7e19a2-b05d-46f8-8e3a-91d2f6c0a7b4
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2185: what the Library page's list, its panel and its add form share.

import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import type { TFunction } from "i18next";
import {
  fetchWritableDomains,
  type LibraryCollection,
  type LibraryDocument,
  type WritableDomains,
} from "../../api/referenceLibrary";
import { WHOLE_ORG } from "../../components/admin/referenceScope";
import { useDomains } from "../../hooks/useAdminQueries";
import { assignableDomainIds } from "../../lib/internalDomains";

/** REQ-2259: `?reviewsDue=1` narrows the Library to the documents whose citations hold review items,
 * the ones Context Health's Documents count counts. */
export const REVIEWS_DUE_PARAM = "reviewsDue";

/** The files the library reads. */
export const ACCEPT = ".html,.htm,.md,.markdown,.txt,.pdf,.docx,.xlsx,.pptx,.xml";

export function when(value: string | null, language: string): string {
  return value ? new Date(value).toLocaleString(language) : "";
}

/** The later of a document's refresh and replacement, or when it was added. */
export function addedOrRefreshed(d: LibraryDocument): string {
  const times = [d.refreshed_at, d.replaced_at].filter((v): v is string => v !== null);
  return times.length ? times.sort().at(-1)! : d.added_at;
}

const NONE_HELD: readonly string[] = [];

/** The choices for who reads a document: the whole organization, or the org's own domains --
 * REQ-2282: only those where the person holds the table registration right, since relating a
 * document to a domain writes that domain's tables. A domain the document already has that the
 * person may not write stays shown, disabled: it is changed through a request to its stewards.
 * `error`: why the writable domains could not be read. */
export function useReaderOptions(held: readonly string[] = NONE_HELD) {
  const { t } = useTranslation();
  const { domains } = useDomains();
  const [writable, setWritable] = useState<WritableDomains | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    let live = true;
    fetchWritableDomains().then(
      (w) => live && setWritable(w),
      (e: unknown) => live && setError(e instanceof Error ? e.message : String(e)),
    );
    return () => {
      live = false;
    };
  }, []);
  const ids = useMemo(() => assignableDomainIds(domains.map((d) => d.id)), [domains]);
  const options = useMemo(() => {
    const may = new Set(writable?.domains ?? []);
    const offered = ids.filter((id) => may.has(id) || held.includes(id));
    const whole = writable?.whole_org === true || held.includes(WHOLE_ORG);
    return [
      ...(whole
        ? [
            {
              value: WHOLE_ORG,
              label: t("referenceLibrary.wholeOrg"),
              disabled: writable?.whole_org !== true,
            },
          ]
        : []),
      ...offered.map((id) => ({ value: id, label: id, disabled: !may.has(id) })),
    ];
  }, [held, ids, t, writable]);
  // REQ-2282: every domain, for a request to the org admins naming a new domain set.
  const everyOption = useMemo(
    () => [
      { value: WHOLE_ORG, label: t("referenceLibrary.wholeOrg") },
      ...ids.map((id) => ({ value: id, label: id })),
    ],
    [ids, t],
  );
  // The person lacks the right in some domain, so a change there is a request (REQ-2282).
  const lacksRight = writable !== null && !writable.whole_org;
  return { options, everyOption, lacksRight, error };
}

/** What a document's index badge says. */
export function indexLabel(doc: LibraryDocument, t: TFunction): string {
  if (doc.index_status === "ready") return t("referenceLibrary.indexReady");
  if (doc.index_status === "failed") return t("referenceLibrary.indexFailed");
  return doc.index_done !== null && doc.index_total !== null
    ? t("referenceLibrary.indexProgress", { done: doc.index_done, total: doc.index_total })
    : t("referenceLibrary.indexIndexing");
}

/** A reader as its badge names it: the whole organization, or a domain. */
export function readerLabel(domain: string, t: TFunction): string {
  return domain === WHOLE_ORG ? t("referenceLibrary.wholeOrg") : domain;
}

/** Every text a document's row shows, which the list's filter searches. */
export function libraryRowTexts(d: LibraryDocument, t: TFunction, language: string): string[] {
  return [
    d.title,
    d.status === "proposed" ? t("referenceLibrary.statusProposed") : "",
    d.source,
    indexLabel(d, t),
    ...d.domains.map((domain) => readerLabel(domain, t)),
    when(addedOrRefreshed(d), language),
  ];
}

/** REQ-2389: the URL parameter naming the open folder's or repository's panel. */
export const COLLECTION_PARAM = "collection";

/** Where a collection reads from, as one line. */
export function collectionSource(c: LibraryCollection): string {
  if (c.source_kind === "github") return c.ref ? `${c.root}@${c.ref}` : c.root;
  // REQ-2389 (amended 2026-12-18): a crawl started from a URI has no files source.
  if (c.uri !== null) return c.uri;
  return c.root ? `${c.source_id}:${c.root}` : `${c.source_id ?? ""}`;
}
