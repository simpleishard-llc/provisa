// Copyright (c) 2026 Kenneth Stott
// Canary: f04e206a-da8d-4469-9996-f98fbb569ded
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2389 (amended 2026-12-18): the Library's Folder import is the Crawler. It starts from a URI
// on a crawl transport, with its own sign-in where the transport signs in here (secret references,
// never a credential), or from a files source's folder; and it follows the links in its documents
// to a crawl depth, on the allowed schemes and hosts (empty: the start's own).

import { describe, it, expect, vi, beforeEach } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "../test-utils/render";

const api = vi.hoisted(() => ({
  fetchLibrary: vi.fn(),
  fetchLibraryDocument: vi.fn(),
  fetchCitedBy: vi.fn(),
  fetchDocumentTerms: vi.fn(),
  retryLibraryDocument: vi.fn(),
  addLibraryDocument: vi.fn(),
  setLibraryDomains: vi.fn(),
  keepLibraryDocument: vi.fn(),
  refreshLibraryDocument: vi.fn(),
  uploadLibraryVersion: vi.fn(),
  removeLibraryDocument: vi.fn(),
  requestLibraryDomains: vi.fn(),
  fetchReviewsDue: vi.fn(),
  fetchWritableDomains: vi.fn(),
  fetchCollections: vi.fn(),
  addLibraryCollection: vi.fn(),
  rescanLibraryCollection: vi.fn(),
  removeLibraryCollection: vi.fn(),
  saveLibraryMarkdown: vi.fn(),
  renameLibraryDocument: vi.fn(),
}));
vi.mock("../api/referenceLibrary", () => api);
vi.mock("../hooks/useAdminQueries", () => ({
  // REQ-2389: the files sources a folder is read through; a database is not one.
  useSources: () => ({
    sources: [
      { id: "docs", type: "files", isSystem: false, path: "s3://corp/docs/*.md" },
      { id: "warehouse", type: "postgresql", isSystem: false },
    ],
  }),
  useDomains: () => ({
    domains: ["sales", "meta", "ontology", "ops", "finance"].map((id) => ({
      id,
      isSystem: id !== "sales" && id !== "finance",
    })),
  }),
}));

// REQ-2259 (amended 2026-12-04): the navbar Domains filter; unnarrowed unless a case sets it.
vi.mock("../context/DomainFilterContext", async () => ({
  useDomainFilter: (await import("../test-utils/navDomains")).useNavDomainFilter,
}));
import { navDomains } from "../test-utils/navDomains";

const rights = vi.hoisted(() => ({ canEdit: true }));
vi.mock("../hooks/useCapability", () => ({ useCapability: () => rights.canEdit }));

import { LibraryPage } from "../pages/library/LibraryPage";

// A name is a link for a viewer who may open its page (EntityLink); this one may open none.
vi.mock("../context/AuthContext", () => ({ useAuth: () => ({ capabilities: [] }) }));

const URL_DOC = {
  id: 3,
  title: "Client onboarding policy",
  source_kind: "url",
  source: "https://policies.example.com/client.html",
  media_type: "text/html",
  status: "kept",
  index_status: "ready",
  index_error: null,
  index_step: null,
  index_done: null,
  index_total: null,
  terms_note: null,
  domains: ["sales"],
  passages: 2,
  added_by: "ada",
  added_at: "2026-10-20T09:12:00Z",
  refreshed_at: null,
  replaced_at: null,
  collection_id: null,
  member_path: null,
  authored: false,
};
const DEFAULTS = { glob: "**/*", exclude_dirs: [".git", "node_modules"] };
const PROPOSED = {
  ...URL_DOC,
  id: 2,
  title: "Payments standard",
  source_kind: "file",
  source: "payments.md",
  status: "proposed",
  domains: ["*"],
};

beforeEach(() => {
  Object.values(api).forEach((fn) => fn.mockReset());
  navDomains.reset();
  rights.canEdit = true;
  api.fetchWritableDomains.mockResolvedValue({ domains: ["sales", "finance"], whole_org: true });
  api.fetchCitedBy.mockResolvedValue({ terms: [], drifted: 0, tags: [], tag_assignments: [] });
  api.fetchDocumentTerms.mockResolvedValue({
    state: "done",
    reason: null,
    step: null,
    batch: null,
    batches: null,
    scan_id: null,
    found: 0,
    waiting: 0,
    terms: [],
  });
  api.fetchLibrary.mockResolvedValue([URL_DOC, PROPOSED]);
  api.fetchCollections.mockResolvedValue({ collections: [], defaults: DEFAULTS });
  api.fetchLibraryDocument.mockImplementation(async (id: number) => ({
    ...(id === 3 ? URL_DOC : PROPOSED),
    passage_list: [
      {
        ordinal: 0,
        section: "Who is a Client",
        heading_path: "Who is a Client",
        page: null,
        parent: null,
        continues: false,
        text: "A Client holds an account.",
      },
    ],
  }));
});

describe("the Crawler", () => {
  const FOLDER = {
    id: 5,
    title: "docs/policies",
    source_kind: "folder",
    source_id: "docs",
    root: "policies",
    uri: null,
    depth: 0,
    follow_schemes: [],
    follow_host_pattern: null,
    sign_in: null,
    ref: null,
    token: null,
    glob: "**/*",
    exclude_dirs: [".git", "node_modules"],
    domains: ["sales"],
    last_commit: null,
    added_by: "ada",
    added_at: "2026-12-10T09:00:00Z",
    scan_status: "ready",
    scan_error: null,
    scanned_at: "2026-12-11T09:00:00Z",
    scan_report: {
      added: 2,
      changed: 1,
      unchanged: 4,
      retired: 1,
      skipped: [{ path: "broken.docx", reason: "could not be read" }],
      to_read: 3,
      read: 3,
    },
    documents: 6,
  };

  const pickReaders = async () => {
    const field = screen.getByTestId("reflib-add-domains");
    fireEvent.click(field);
    const listbox = document.getElementById(field.getAttribute("aria-controls") ?? "");
    if (!listbox) throw new Error("Readers opened no list");
    fireEvent.click(await within(listbox).findByRole("option", { name: "sales", hidden: true }));
  };

  const openCrawler = async () => {
    fireEvent.click(await screen.findByTestId("reflib-add"));
    fireEvent.click(screen.getByRole("radio", { name: "Crawler" }));
  };

  const enterUri = (uri: string) => {
    const field = screen.getByTestId("reflib-add-uri");
    fireEvent.change(field, { target: { value: uri } });
    fireEvent.blur(field);
  };

  const pickOption = async (testId: string, name: string) => {
    const field = screen.getByTestId(testId);
    fireEvent.click(field);
    const listbox = document.getElementById(field.getAttribute("aria-controls") ?? "");
    if (!listbox) throw new Error(`${testId} opened no list`);
    fireEvent.click(await within(listbox).findByRole("option", { name, hidden: true }));
  };

  const CRAWL = {
    ...FOLDER,
    id: 7,
    title: "s3://bucket/docs",
    source_id: null,
    root: "s3://bucket/docs",
    uri: "s3://bucket/docs",
    depth: 2,
    follow_schemes: ["https"],
    follow_host_pattern: "wiki\\.example\\.com|acme\\.org",
    sign_in: null,
    scan_status: "scanning",
    scan_report: null,
    scanned_at: null,
  };

  // REQ-2389 (amended 2026-12-18): the Folder import is renamed Crawler and takes a URI directly.
  it("names the import Crawler, with no Folder tab", async () => {
    render(<LibraryPage />);
    fireEvent.click(await screen.findByTestId("reflib-add"));
    expect(screen.getByRole("radio", { name: "Crawler" })).toBeInTheDocument();
    expect(screen.queryByRole("radio", { name: "Folder" })).toBeNull();
  });

  it("adds a crawler from a URI with its depth, allowed schemes and allowed hosts", async () => {
    api.addLibraryCollection.mockResolvedValue(CRAWL);
    render(<LibraryPage />);
    await openCrawler();
    // A URI is the default start; the files source and its folder are not asked for.
    expect(screen.queryByTestId("reflib-add-source")).toBeNull();
    expect(screen.queryByTestId("reflib-add-root")).toBeNull();
    enterUri("s3://bucket/docs");
    expect(screen.getByTestId("reflib-add-depth")).toHaveValue("0");
    fireEvent.change(screen.getByTestId("reflib-add-depth"), { target: { value: "2" } });
    await pickOption("reflib-add-follow-schemes", "https");
    const hosts = screen.getByTestId("reflib-add-follow-hosts");
    fireEvent.change(hosts, { target: { value: "wiki\\.example\\.com|acme\\.org" } });
    expect(screen.getByTestId("reflib-add-glob")).toHaveAttribute("placeholder", "**/*");
    expect(
      screen.getByTestId("reflib-add-exclude").closest(".mantine-TagsInput-root"),
    ).toHaveTextContent("node_modules");
    // s3 signs in from the server's environment: the form asks for no sign-in.
    expect(screen.queryByTestId("reflib-add-signin-tenant")).toBeNull();
    expect(screen.queryByTestId("reflib-add-signin-key")).toBeNull();
    await pickReaders();
    fireEvent.click(screen.getByTestId("reflib-add-save"));
    await waitFor(() =>
      expect(api.addLibraryCollection).toHaveBeenCalledWith({
        kind: "folder",
        uri: "s3://bucket/docs",
        depth: 2,
        follow_schemes: ["https"],
        follow_host_pattern: "wiki\\.example\\.com|acme\\.org",
        domains: ["sales"],
      }),
    );
    expect(await screen.findByTestId("reflib-collection-detail-7")).toBeInTheDocument();
    expect(api.addLibraryDocument).not.toHaveBeenCalled();
  });

  // The depth counts links, not folders: with none followed, where they may lead is not asked.
  it("asks where links may lead only once some are followed", async () => {
    render(<LibraryPage />);
    await openCrawler();
    const depth = screen.getByLabelText(/Link depth/);
    expect(depth).toBe(screen.getByTestId("reflib-add-depth"));
    expect(screen.queryByTestId("reflib-add-follow-schemes")).toBeNull();
    expect(screen.queryByTestId("reflib-add-follow-hosts")).toBeNull();
    fireEvent.change(depth, { target: { value: "1" } });
    expect(screen.getByTestId("reflib-add-follow-schemes")).toBeInTheDocument();
    expect(screen.getByTestId("reflib-add-follow-hosts")).toBeInTheDocument();
  });

  it("offers every crawl transport and the web as allowed schemes, s3a being s3", async () => {
    render(<LibraryPage />);
    await openCrawler();
    fireEvent.change(screen.getByTestId("reflib-add-depth"), { target: { value: "1" } });
    const field = screen.getByTestId("reflib-add-follow-schemes");
    fireEvent.click(field);
    const listbox = document.getElementById(field.getAttribute("aria-controls") ?? "");
    if (!listbox) throw new Error("Allowed schemes opened no list");
    const offered = within(listbox)
      .getAllByRole("option", { hidden: true })
      .map((o) => o.textContent);
    expect(offered).toEqual([
      "file",
      "ftp",
      "sftp",
      "s3",
      "onedrive",
      "gdrive",
      "sharepoint",
      "http",
      "https",
    ]);
  });

  // Maintainer 2026-12-19: the crawl starts from one field, the folder's address; a saved
  // connection is a secondary choice that lends its sign-in, and the address stays the one field.
  it("adds a crawler from the folder's address alone", async () => {
    api.addLibraryCollection.mockResolvedValue(CRAWL);
    render(<LibraryPage />);
    await openCrawler();
    expect(screen.getByLabelText(/Folder to crawl/)).toBe(screen.getByTestId("reflib-add-uri"));
    expect(screen.queryByTestId("reflib-add-source")).toBeNull();
    enterUri("file:///data/docs/");
    await pickReaders();
    fireEvent.click(screen.getByTestId("reflib-add-save"));
    await waitFor(() =>
      expect(api.addLibraryCollection).toHaveBeenCalledWith({
        kind: "folder",
        uri: "file:///data/docs/",
        domains: ["sales"],
      }),
    );
  });

  it("uses a saved connection's sign-in for the folder's full address", async () => {
    api.addLibraryCollection.mockResolvedValue({
      ...FOLDER,
      scan_status: "scanning",
      scan_report: null,
      scanned_at: null,
    });
    render(<LibraryPage />);
    await openCrawler();
    expect(screen.queryByTestId("reflib-add-root")).toBeNull();
    fireEvent.click(screen.getByLabelText("Use a saved connection's sign-in"));
    const source = screen.getByTestId("reflib-add-source");
    expect(source).toHaveAccessibleName(/^Saved connection/);
    fireEvent.click(source);
    const options = document.getElementById(source.getAttribute("aria-controls") ?? "");
    if (!options) throw new Error("Saved connection opened no list");
    expect(within(options).queryByRole("option", { name: "warehouse", hidden: true })).toBeNull();
    fireEvent.click(within(options).getByRole("option", { name: "docs", hidden: true }));
    // A full address typed into the one field is not refused: it is read inside the connection.
    enterUri("s3://corp/docs/policies");
    fireEvent.change(screen.getByTestId("reflib-add-depth"), { target: { value: "1" } });
    await pickReaders();
    fireEvent.click(screen.getByTestId("reflib-add-save"));
    await waitFor(() =>
      expect(api.addLibraryCollection).toHaveBeenCalledWith({
        kind: "folder",
        source_id: "docs",
        root: "policies",
        depth: 1,
        domains: ["sales"],
      }),
    );
    expect(await screen.findByTestId("reflib-collection-detail-5")).toBeInTheDocument();
  });

  it("takes a folder inside the saved connection, typed as a path", async () => {
    api.addLibraryCollection.mockResolvedValue(FOLDER);
    render(<LibraryPage />);
    await openCrawler();
    fireEvent.click(screen.getByLabelText("Use a saved connection's sign-in"));
    await pickOption("reflib-add-source", "docs");
    enterUri("policies");
    await pickReaders();
    fireEvent.click(screen.getByTestId("reflib-add-save"));
    await waitFor(() =>
      expect(api.addLibraryCollection).toHaveBeenCalledWith({
        kind: "folder",
        source_id: "docs",
        root: "policies",
        domains: ["sales"],
      }),
    );
  });

  it("refuses an address outside the saved connection's folder", async () => {
    render(<LibraryPage />);
    await openCrawler();
    fireEvent.click(screen.getByLabelText("Use a saved connection's sign-in"));
    await pickOption("reflib-add-source", "docs");
    enterUri("s3://other/docs");
    await pickReaders();
    fireEvent.click(screen.getByTestId("reflib-add-save"));
    expect(
      await screen.findByText(
        "This folder is outside the saved connection's folder s3://corp/docs; type a folder inside it.",
      ),
    ).toBeInTheDocument();
    expect(api.addLibraryCollection).not.toHaveBeenCalled();
  });

  it("asks for the folder to crawl, and never mentions a connection that was not chosen", async () => {
    render(<LibraryPage />);
    await openCrawler();
    await pickReaders();
    fireEvent.click(screen.getByTestId("reflib-add-save"));
    const asked = await screen.findByText("Type the address of the folder to crawl.");
    expect(asked).toBeInTheDocument();
    for (const typed of ["/data/docs", "https://example.com/docs"]) {
      enterUri(typed);
      fireEvent.click(screen.getByTestId("reflib-add-save"));
      await waitFor(() => expect(document.body).not.toHaveTextContent(/files source/i));
      expect(document.body).not.toHaveTextContent(/saved connection's folder|Choose the saved/i);
    }
    expect(api.addLibraryCollection).not.toHaveBeenCalled();
  });

  it("asks for the saved connection only when that option is chosen", async () => {
    render(<LibraryPage />);
    await openCrawler();
    fireEvent.click(screen.getByLabelText("Use a saved connection's sign-in"));
    enterUri("policies");
    await pickReaders();
    fireEvent.click(screen.getByTestId("reflib-add-save"));
    expect(
      await screen.findByText(
        "Choose the saved connection, or untick Use a saved connection's sign-in.",
      ),
    ).toBeInTheDocument();
    expect(api.addLibraryCollection).not.toHaveBeenCalled();
  });

  it("refuses a URI on a scheme the crawl does not read, and adds nothing", async () => {
    render(<LibraryPage />);
    await openCrawler();
    enterUri("https://example.com/docs");
    expect(
      await screen.findByText(
        "The crawl cannot read https:// addresses; type one that starts with file://, s3://, sftp://, ftp://, sharepoint://, onedrive:// or gdrive://.",
      ),
    ).toBeInTheDocument();
    await pickReaders();
    fireEvent.click(screen.getByTestId("reflib-add-save"));
    await waitFor(() => expect(api.addLibraryCollection).not.toHaveBeenCalled());
  });

  it("signs in to SharePoint with a tenant, a client and a secret reference", async () => {
    api.addLibraryCollection.mockResolvedValue(CRAWL);
    render(<LibraryPage />);
    await openCrawler();
    enterUri("sharepoint://contoso.sharepoint.com/sites/policies/Shared Documents");
    // A secret reference is typed in the open, never a password field.
    expect(screen.getByTestId("reflib-add-signin-secret")).not.toHaveAttribute("type", "password");
    expect(screen.getByTestId("reflib-add-signin-secret")).toHaveAttribute(
      "placeholder",
      "${secret:NAME}",
    );
    fireEvent.change(screen.getByTestId("reflib-add-signin-tenant"), {
      target: { value: "contoso-tenant" },
    });
    fireEvent.change(screen.getByTestId("reflib-add-signin-client"), {
      target: { value: "app-id" },
    });
    fireEvent.change(screen.getByTestId("reflib-add-signin-secret"), {
      target: { value: "${secret:SP_SECRET}" },
    });
    await pickReaders();
    fireEvent.click(screen.getByTestId("reflib-add-save"));
    await waitFor(() =>
      expect(api.addLibraryCollection).toHaveBeenCalledWith({
        kind: "folder",
        uri: "sharepoint://contoso.sharepoint.com/sites/policies/Shared Documents",
        sign_in: {
          database: "contoso-tenant",
          username: "app-id",
          password: "${secret:SP_SECRET}",
        },
        domains: ["sales"],
      }),
    );
  });

  it("asks for a drive's sign-in before adding its crawler", async () => {
    render(<LibraryPage />);
    await openCrawler();
    enterUri("onedrive://me/Documents");
    await pickReaders();
    fireEvent.click(screen.getByTestId("reflib-add-save"));
    expect(
      await screen.findByText("Type the tenant ID, client ID and client secret to sign in."),
    ).toBeInTheDocument();
    expect(api.addLibraryCollection).not.toHaveBeenCalled();
  });

  it("signs in to Google Drive with a service account key reference, or an OAuth client", async () => {
    api.addLibraryCollection.mockResolvedValue(CRAWL);
    render(<LibraryPage />);
    await openCrawler();
    enterUri("gdrive://root/Policies");
    expect(screen.queryByTestId("reflib-add-signin-tenant")).toBeNull();
    fireEvent.change(screen.getByTestId("reflib-add-signin-key"), {
      target: { value: "${secret:GDRIVE_KEY}" },
    });
    fireEvent.change(screen.getByTestId("reflib-add-signin-subject"), {
      target: { value: "ada@example.com" },
    });
    await pickReaders();
    fireEvent.click(screen.getByTestId("reflib-add-save"));
    await waitFor(() =>
      expect(api.addLibraryCollection).toHaveBeenCalledWith({
        kind: "folder",
        uri: "gdrive://root/Policies",
        sign_in: {
          password: "${secret:GDRIVE_KEY}",
          mapping: { gdrive_auth: "service_account", gdrive_subject: "ada@example.com" },
        },
        domains: ["sales"],
      }),
    );
    api.addLibraryCollection.mockClear();
    fireEvent.click(await screen.findByTestId("reflib-add"));
    fireEvent.click(screen.getByRole("radio", { name: "Crawler" }));
    enterUri("gdrive://root/Policies");
    await pickOption("reflib-add-signin-gdrive-auth", "OAuth (refresh token)");
    expect(screen.queryByTestId("reflib-add-signin-key")).toBeNull();
    fireEvent.change(screen.getByTestId("reflib-add-signin-client"), {
      target: { value: "client-1" },
    });
    fireEvent.change(screen.getByTestId("reflib-add-signin-secret"), {
      target: { value: "${secret:GDRIVE_CLIENT}" },
    });
    fireEvent.change(screen.getByTestId("reflib-add-signin-refresh"), {
      target: { value: "${secret:GDRIVE_REFRESH}" },
    });
    await pickReaders();
    fireEvent.click(screen.getByTestId("reflib-add-save"));
    await waitFor(() =>
      expect(api.addLibraryCollection).toHaveBeenCalledWith({
        kind: "folder",
        uri: "gdrive://root/Policies",
        sign_in: {
          username: "client-1",
          password: "${secret:GDRIVE_CLIENT}",
          mapping: { gdrive_auth: "oauth", refresh_token: "${secret:GDRIVE_REFRESH}" },
        },
        domains: ["sales"],
      }),
    );
  });

  it("lists a crawler by the URI it starts from", async () => {
    api.fetchCollections.mockResolvedValue({
      collections: [{ ...CRAWL, scan_status: "ready" }],
      defaults: DEFAULTS,
    });
    render(<LibraryPage />);
    const row = await screen.findByTestId("reflib-collection-7");
    expect(row).toHaveTextContent("s3://bucket/docs");
    expect(row).not.toHaveTextContent("null");
  });
});
