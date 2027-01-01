// Copyright (c) 2026 Kenneth Stott
// Canary: 3b6f0e52-8c1d-4a97-b2e4-5d9a71c0f826
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2185: the org's reference library, as the Library page reads and changes it. A file travels
// as base64 in the JSON body, as every admin upload does.

import { requestFailed, serverMessage } from "../i18n/serverMessage";
import { selectedDomainsQuery } from "./selectedDomains";
import { changesTables } from "./servedTables";

const API_BASE = import.meta.env.VITE_API_BASE || "";
const BASE = `${API_BASE}/admin/reference-library/documents`;
const TERMS = `${API_BASE}/admin/reference-library/terms`;

export type DocumentStatus = "proposed" | "kept";
/** REQ-2389: `folder` and `github` are files of a folder or repository (`collection_id`). */
export type SourceKind = "file" | "url" | "folder" | "github";
/** Where a document's background job has got to. Citations and assistants use a ready one. */
export type IndexStatus = "indexing" | "ready" | "failed";

/** A library document as the server reports it. `domains` is `["*"]` for the whole org. */
export interface LibraryDocument {
  id: number;
  title: string;
  source_kind: SourceKind;
  source: string;
  media_type: string;
  status: DocumentStatus;
  index_status: IndexStatus;
  /** Why it failed; a retry runs the job again. */
  index_error: string | null;
  /** While indexing: `reading`, then `indexing` with the passages done of the total. */
  index_step: string | null;
  index_done: number | null;
  index_total: number | null;
  /** Why its terms were not looked for once it was ready; its panel reads it with what came of the
   * search (`fetchDocumentTerms`). */
  terms_note: string | null;
  domains: string[];
  passages: number;
  added_by: string | null;
  added_at: string;
  refreshed_at: string | null;
  replaced_at: string | null;
  /** REQ-2389: the folder or repository the document is a file of, and its path there. */
  collection_id: number | null;
  member_path: string | null;
  /** REQ-2185 (amended 2026-12-18): written in Provisa, so its Markdown is edited here. */
  authored: boolean;
}

export interface LibraryPassage {
  ordinal: number;
  section: string | null;
  /** The headings the passage sits under, outermost first, its section's own last (REQ-2389). */
  heading_path: string | null;
  page: number | null;
  /** The first passage of the section above its own; null at the top. */
  parent: number | null;
  /** Whether it opens inside the paragraph the passage before it ends in. */
  continues: boolean;
  text: string;
}

export interface LibraryDocumentDetail extends LibraryDocument {
  passage_list: LibraryPassage[];
  /** A written document's Markdown; null for any other. */
  markdown: string | null;
  /** REQ-2185 (amended 2026-12-19): whether its editor saves it -- a written document, or a
   * folder's Markdown file on a mount Provisa writes to -- and, when not, why. */
  editable: boolean;
  read_only_reason: string | null;
  /** REQ-2389 (amended 2026-12-19): how a PDF's or plain text's structure was read; null for any
   * other format. */
  reading: LibraryReading | null;
}

/** One heading level's style in a reading profile: a field left out says nothing. A PDF's level
 * names size, bold, italic, caps, numbered and font; plain text's names the cues it carries: caps,
 * numbered, underline, alone, lead and words. */
export interface HeadingStyle {
  size?: number;
  bold?: boolean;
  italic?: boolean;
  caps?: boolean;
  /** An example of the level's heading number: 1.2, A., (a), Article 1. */
  numbered?: string;
  font?: string;
  /** The row of characters on the line under it. */
  underline?: "=" | "-";
  /** It stands alone between blank lines. */
  alone?: boolean;
  /** It ends in a colon over an indented block. */
  lead?: boolean;
  /** The most words a heading of the level has. */
  words?: number;
}

/** The pages (from 1) a PDF's table of contents or index runs over. */
export interface PageSpan {
  first_page: number;
  last_page: number;
}

/** The lines (from 1, blank lines and underline rows not counted) a plain text's table of contents
 * or index runs over. */
export interface LineSpan {
  first_line: number;
  last_line: number;
}

/** A PDF is placed by page, plain text by line. */
export type ReadingSpan = PageSpan | LineSpan;

/** REQ-2389 (amended 2026-12-19): how a PDF or plain text is read: where its table of contents and index run,
 * and the style of each heading level, outermost first. */
export interface ReadingProfile {
  contents: ReadingSpan | null;
  index: ReadingSpan | null;
  levels: HeadingStyle[];
}

/** How a PDF's or plain text's structure was read: by what its author declared, its heading numbers, the lines
 * set apart from its body text, a reading profile, or position alone. */
export type ReadingStructure = "declared" | "numbered" | "visual" | "profile" | "position";

export interface LibraryReading {
  structure: ReadingStructure;
  /** The profile kept for its content: the org's model's (with its name, and why it was not used
   * when it did not fit) or a steward's correction (with who made it). */
  profile: {
    source: "model" | "steward";
    profile: ReadingProfile | null;
    model?: string;
    refused?: string | null;
    by?: string | null;
  } | null;
  /** Whether a steward may correct its profile: a PDF or plain text the rules found no
   * structure in. */
  correctable: boolean;
}

/** The Markdown a document's editor opens: a written document's text, or a folder's Markdown
 * file as its mount holds it now with the stamp its save is compared with (null for a written
 * one); `reason` says why a document is not edited here. */
export type OpenedMarkdown =
  | { editable: true; reason: null; markdown: string; stamp: string | null }
  | { editable: false; reason: string; markdown: null; stamp: null };

/** A document to add: by its URL, by a file, or written here in Markdown with its title. */
export type NewDocument =
  | { url: string; domains: string[]; title?: string }
  | { file: File; domains: string[]; title?: string }
  | { markdown: string; domains: string[]; title: string };

async function ok<T>(res: Response, op: string): Promise<T> {
  if (!res.ok) {
    const data = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(serverMessage(data, requestFailed(op, res.status)));
  }
  return res.json() as Promise<T>;
}

function send(method: string, body?: unknown): RequestInit {
  return body === undefined
    ? { method }
    : { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
}

/** The file's bytes as base64. */
export async function base64Of(file: File): Promise<string> {
  const bytes = new Uint8Array(await file.arrayBuffer());
  let binary = "";
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunk));
  }
  return btoa(binary);
}

async function upload(file: File): Promise<{ file_name: string; content_b64: string }> {
  return { file_name: file.name, content_b64: await base64Of(file) };
}

/** REQ-2282: the domains the caller may relate a document to (where it holds the table
 * registration right); `whole_org` when that right reaches every domain. */
export interface WritableDomains {
  domains: string[];
  whole_org: boolean;
}

export async function fetchWritableDomains(): Promise<WritableDomains> {
  return ok(
    await fetch(`${API_BASE}/admin/reference-library/writable-domains`),
    "Writable domains",
  );
}

export async function fetchLibrary(): Promise<LibraryDocument[]> {
  const body = await ok<{ documents: LibraryDocument[] }>(await fetch(BASE), "Reference library");
  return body.documents;
}

export async function fetchLibraryDocument(id: number): Promise<LibraryDocumentDetail> {
  return ok(await fetch(`${BASE}/${id}`), "Reference library document");
}

export async function addLibraryDocument(doc: NewDocument): Promise<LibraryDocument> {
  const title = doc.title?.trim() ? { title: doc.title.trim() } : {};
  const source =
    "url" in doc
      ? { url: doc.url }
      : "markdown" in doc
        ? { markdown: doc.markdown }
        : await upload(doc.file);
  return ok(
    await changesTables(fetch(BASE, send("POST", { ...source, ...title, domains: doc.domains }))),
    "Add document",
  );
}

/** A term's citation of a document: where the words are, and whether they still are. */
export interface LibraryCitation {
  term_id: number;
  term: string;
  ordinal: number;
  section: string | null;
  heading_path: string | null;
  page: number | null;
  quote: string;
  state: "current" | "drifted";
}

/** A tag's definition, or a tag on an object, citing the document or one of its sections. */
export interface LibraryTagCitation {
  section_heading: string | null;
  /** The headings the section sits under, outermost first; null for a page or once it is gone. */
  heading_path: string | null;
  section_page: number | null;
  text_sha256: string;
  cited_by: string | null;
  cited_at: string;
  state: "current" | "drifted" | "broken";
  needs_review: boolean;
}

export interface LibraryTagCitedBy extends LibraryTagCitation {
  tag_id: string;
}

export interface LibraryAssignmentCitedBy extends LibraryTagCitedBy {
  object_type: string;
  object_key: string;
  /** The object as a user names it (a column as domain.table.column, a section by its document's
   *  title), never its internal id. */
  object_name: string;
  /** A row rule as a configuration names it: its role and its target; null on any other object. */
  rls_rule: {
    role_id: string;
    table_id?: string;
    domain_id?: string;
    action_name?: string;
    tag_id?: string;
    rights: string[];
  } | null;
}

export interface LibraryCitedBy {
  terms: LibraryCitation[];
  drifted: number;
  tags: LibraryTagCitedBy[];
  tag_assignments: LibraryAssignmentCitedBy[];
}

export async function fetchCitedBy(id: number): Promise<LibraryCitedBy> {
  return ok(await fetch(`${BASE}/${id}/cited-by`), "Document citations");
}

/** REQ-2185 (amended 2026-12-24): a term the last finished search found in a document. */
export interface DocumentTerm {
  name: string;
  state: "in_ontology" | "waiting" | "other_name";
  /** The ontology term it is, or is another name for. */
  term_id: number | null;
  term: string | null;
  /** Its draft in the review queue, while it waits for review. */
  draft_id: number | null;
}

/** What came of a document's last search for terms, and what the last finished one found. */
export interface DocumentTerms {
  state: "running" | "done" | "failed" | "not_run";
  /** Why the search failed or was not run; null when none was asked for. */
  reason: string | null;
  step: "reading" | "merging" | null;
  batch: number | null;
  batches: number | null;
  /** The last finished search, which the counts and the terms are of. */
  scan_id: number | null;
  found: number;
  waiting: number;
  terms: DocumentTerm[];
}

export async function fetchDocumentTerms(id: number): Promise<DocumentTerms> {
  return ok(await fetch(`${BASE}/${id}/terms`), "Document terms");
}

export async function retryLibraryDocument(id: number): Promise<LibraryDocument> {
  return ok(await changesTables(fetch(`${BASE}/${id}/retry`, send("POST"))), "Retry document");
}

export async function setLibraryDomains(id: number, domains: string[]): Promise<LibraryDocument> {
  return ok(
    await changesTables(fetch(`${BASE}/${id}`, send("PATCH", { domains }))),
    "Change domains",
  );
}

/** REQ-2282: ask the org admins to set a document's domains to `domains` -- the ordinary request a
 * person raises where they lack the table registration right in a domain added or removed. */
export async function requestLibraryDomains(
  id: number,
  domains: string[],
): Promise<{ id: number; status: string }> {
  return ok(
    await fetch(`${BASE}/${id}/domain-request`, send("POST", { domains })),
    "Request domains",
  );
}

/** REQ-2185 (amended 2026-12-19): the Markdown a document's editor opens. */
export async function fetchLibraryMarkdown(id: number): Promise<OpenedMarkdown> {
  return ok(await fetch(`${BASE}/${id}/markdown`), "Open document");
}

/** REQ-2185 (amended 2026-12-18): a document saved again with its edited Markdown. A folder's
 * file (amended 2026-12-19) is written back if it is as it was when opened at `stamp`; the reply
 * carries the stamp it is at now (null for a written document). */
export async function saveLibraryMarkdown(
  id: number,
  markdown: string,
  stamp: string | null = null,
): Promise<LibraryDocument & { stamp: string | null }> {
  const body = stamp === null ? { markdown } : { markdown, stamp };
  return ok(
    await changesTables(fetch(`${BASE}/${id}/markdown`, send("PUT", body))),
    "Save document",
  );
}

/** A document's new title. */
export async function renameLibraryDocument(id: number, title: string): Promise<LibraryDocument> {
  return ok(await fetch(`${BASE}/${id}`, send("PATCH", { title })), "Rename document");
}

export async function keepLibraryDocument(id: number): Promise<LibraryDocument> {
  return ok(await fetch(`${BASE}/${id}`, send("PATCH", { status: "kept" })), "Keep document");
}

export async function refreshLibraryDocument(id: number): Promise<LibraryDocument> {
  return ok(await changesTables(fetch(`${BASE}/${id}/refresh`, send("POST"))), "Refresh document");
}

export async function uploadLibraryVersion(id: number, file: File): Promise<LibraryDocument> {
  return ok(
    await changesTables(fetch(`${BASE}/${id}/version`, send("POST", await upload(file)))),
    "Upload new version",
  );
}

/** REQ-2389 (amended 2026-12-19): a steward's correction of a PDF's or plain text's reading
 * profile. */
export async function correctReadingProfile(
  id: number,
  profile: ReadingProfile,
): Promise<{ reading: LibraryReading }> {
  return ok(
    await changesTables(fetch(`${BASE}/${id}/reading-profile`, send("PUT", { profile }))),
    "Correct reading profile",
  );
}

export async function removeLibraryDocument(id: number): Promise<void> {
  await ok(await changesTables(fetch(`${BASE}/${id}`, send("DELETE"))), "Remove document");
}

/** REQ-2259, REQ-2208: a document the caller reads whose citations hold review items. */
export interface DocumentReviewsDue {
  id: number;
  title: string;
  reviews: number;
}

/** REQ-2259 (amended 2026-12-04): the documents of the navbar's selection (null: every one the
 * caller reads). */
export async function fetchReviewsDue(
  domains: ReadonlySet<string> | null,
): Promise<{ documents: DocumentReviewsDue[] }> {
  return ok(
    await fetch(`${API_BASE}/admin/reference-library/reviews-due${selectedDomainsQuery(domains)}`),
    "Reviews due",
  );
}

/** A library document, or a section of it, a glossary term cites (REQ-2208, REQ-2179): a passage a
 * scan found it in (``scan``: ``proposed`` while its draft awaits review, which accepts it by
 * merging the draft into the term), or a section picked for it on its panel (``picked``). */
export interface TermDocumentCitation {
  key: string;
  origin: "scan" | "picked";
  status: "accepted" | "proposed";
  document_id: number | null;
  document_title: string;
  section_heading: string | null;
  heading_path: string | null;
  section_page: number | null;
  state: "current" | "drifted" | "broken";
  needs_review: boolean;
  quote: string | null;
  ordinal: number | null;
  draft_id: number | null;
  cite_key: string | null;
  cited_by: string | null;
}

/** A document, and a section of it by heading or (with none) by page; neither is the whole. */
export interface TermCitationPlace {
  document_id: number;
  section_heading: string | null;
  section_page: number | null;
}

export async function fetchTermCitations(termId: number): Promise<TermDocumentCitation[]> {
  const body = await ok<{ citations: TermDocumentCitation[] }>(
    await fetch(`${TERMS}/${termId}/citations`),
    "Term documents",
  );
  return body.citations;
}

/** REQ-2179, REQ-2208 (amended 2026-12-16): a section that defines a term, cited by its Defined
 * tag. */
export interface DefiningSection {
  key: string;
  document_id: number | null;
  document_title: string;
  section_heading: string | null;
  heading_path: string | null;
  section_page: number | null;
  state: "current" | "drifted" | "broken";
  needs_review: boolean;
  cited_by: string | null;
}

/** The library sections that define the term, among the documents the caller may read. */
export async function fetchTermDefiningSections(termId: number): Promise<DefiningSection[]> {
  const body = await ok<{ sections: DefiningSection[] }>(
    await fetch(`${TERMS}/${termId}/defined`),
    "Defining sections",
  );
  return body.sections;
}

/** The term cites ``place``; citing it again records its text as it reads now. */
export async function citeForTerm(
  termId: number,
  place: TermCitationPlace,
): Promise<TermDocumentCitation> {
  return ok(await fetch(`${TERMS}/${termId}/citations`, send("POST", place)), "Cite a document");
}

/** Take a citation off the term: a picked one by its key, a scan's by its draft and quote. */
export async function unciteForTerm(termId: number, c: TermDocumentCitation): Promise<void> {
  const params = new URLSearchParams(
    c.origin === "picked"
      ? { cite_key: c.cite_key as string }
      : { draft_id: String(c.draft_id), quote: c.quote as string },
  );
  await ok(
    await fetch(`${TERMS}/${termId}/citations?${params.toString()}`, send("DELETE")),
    "Remove a citation",
  );
}

// REQ-2389: folders and GitHub repositories, each matching file a library document.

const COLLECTIONS = `${API_BASE}/admin/reference-library/collections`;

/** Where a folder's or repository's background scan has got to. */
export type ScanStatus = "scanning" | "ready" | "failed";

/** A file a scan could not take, with why. */
export interface ScanSkip {
  path: string;
  reason: string;
}

export interface ScanReport {
  added: number;
  changed: number;
  unchanged: number;
  retired: number;
  skipped: ScanSkip[];
  to_read: number;
  read: number;
}

export interface LibraryCollection {
  id: number;
  title: string;
  source_kind: "folder" | "github";
  /** A folder's files source, and its path under the source's directory. */
  source_id: string | null;
  /** A folder's path under its source; a repository's address; a crawl's URI. */
  root: string;
  /** REQ-2389 (amended 2026-12-18): the URI a crawl starts from, read with no files source. */
  uri: string | null;
  /** How many links deep a crawl follows; 0 reads the matched files only. */
  depth: number;
  /** The schemes a crawl's links are followed on; empty is the start's own. */
  follow_schemes: string[];
  /** The regular expression a link's whole host must match; null is the start's own host. */
  follow_host_pattern: string | null;
  /** A crawl's sign-in to a drive, its credentials secret references. */
  sign_in: CrawlSignIn | null;
  ref: string | null;
  /** A secret reference, never a token. */
  token: string | null;
  glob: string;
  exclude_dirs: string[];
  domains: string[];
  last_commit: string | null;
  added_by: string | null;
  added_at: string;
  scan_status: ScanStatus;
  scan_error: string | null;
  scanned_at: string | null;
  scan_report: ScanReport | null;
  documents: number;
}

export interface LibraryCollectionDetail extends LibraryCollection {
  document_list: LibraryDocument[];
}

/** A crawl's sign-in to onedrive://, sharepoint:// or gdrive://: a files source's own fields
 * (tenant id as `database`, client id as `username`, client secret or service account key as
 * `password`), the password and refresh token secret references, never the credential itself. */
export interface CrawlSignIn {
  database?: string;
  username?: string;
  password?: string;
  mapping?: { gdrive_auth?: string; gdrive_subject?: string; refresh_token?: string };
}

/** How deep and where a crawl's links are followed; left out, the server's default (depth 0, the
 * start's own scheme and host). */
interface CrawlFollow {
  depth?: number;
  follow_schemes?: string[];
  follow_host_pattern?: string;
}

/** A folder or repository to add; an empty glob or excluded list takes the server's default. */
export type NewCollection =
  | ({
      kind: "folder";
      uri: string;
      sign_in?: CrawlSignIn;
      glob?: string;
      exclude_dirs?: string[];
      domains: string[];
    } & CrawlFollow)
  | ({
      kind: "folder";
      source_id: string;
      root: string;
      glob?: string;
      exclude_dirs?: string[];
      domains: string[];
    } & CrawlFollow)
  | {
      kind: "github";
      repository: string;
      ref?: string;
      token?: string;
      glob?: string;
      exclude_dirs?: string[];
      domains: string[];
    };

/** What a new folder or repository is read with when its glob and excluded directories are left
 * as they are. */
export interface CollectionDefaults {
  glob: string;
  exclude_dirs: string[];
}

export async function fetchCollections(): Promise<{
  collections: LibraryCollection[];
  defaults: CollectionDefaults;
}> {
  return ok(await fetch(COLLECTIONS), "Folders and repositories");
}

export async function fetchCollection(id: number): Promise<LibraryCollectionDetail> {
  return ok(await fetch(`${COLLECTIONS}/${id}`), "Folder or repository");
}

export async function addLibraryCollection(c: NewCollection): Promise<LibraryCollection> {
  return ok(await changesTables(fetch(COLLECTIONS, send("POST", c))), "Add folder or repository");
}

export async function rescanLibraryCollection(id: number): Promise<LibraryCollection> {
  return ok(await changesTables(fetch(`${COLLECTIONS}/${id}/rescan`, send("POST"))), "Rescan");
}

export async function removeLibraryCollection(id: number): Promise<void> {
  await ok(
    await changesTables(fetch(`${COLLECTIONS}/${id}`, send("DELETE"))),
    "Remove folder or repository",
  );
}
