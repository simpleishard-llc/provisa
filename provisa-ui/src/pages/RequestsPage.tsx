// Copyright (c) 2026 Kenneth Stott
// Canary: e5b79d29-d34a-4d18-9605-5817d958161e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { ListOrdered } from "lucide-react";
import { domainNames } from "../components/entityName";
import { DetailFields } from "../components/detail/DetailFields";
import { PanelActions, SplitPane } from "../components/list/SplitPane";
import { useRememberedDetail } from "../components/list/useDetailParam";
import { detailListOf, searchNarrowing, shownBy, type Narrowing } from "../components/list/leftOut";
import { useUrlFilter } from "../components/list/useUrlFilter";
import { useRequiredFields } from "../components/form/useRequiredFields";
import { PageTitle } from "../components/PageTitle";
import { useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useRememberedChoice } from "../hooks/useRememberedChoice";
import { useTranslation } from "react-i18next";
import { FormField, FormFooter, FormLayout } from "../components/form/FormLayout";
import {
  Alert,
  Badge,
  Button,
  Group,
  Stack,
  Table,
  Tabs,
  Text,
  VisuallyHidden,
} from "@mantine/core";
import { Select } from "../components/Select";
import { ModalLayout } from "../components/modal/ModalLayout";
import { FilterInput } from "../components/admin/FilterInput";
import { serverMessage, requestFailed, type ServerMessageShape } from "../i18n/serverMessage";
import {
  ListTable,
  ListHead,
  ListRow,
  ListEmpty,
  ListItems,
  ListPager,
} from "../components/list/ListTable";
import { useListSortGroup, type ListColumn } from "../components/list/useListSortGroup";
import { Tip } from "../components/Tip";
import { useAuth } from "../context/AuthContext";
import { RequestDeliverySetting } from "../components/admin/RequestDeliverySetting";

import { RelativeTime } from "../components/RelativeTime";
import { narrowerRoleOfRequest, ROLE_TOO_BROAD, type Breadth } from "../api/accessRequests";
import { narrowerTarget, type AccessTarget } from "../components/requests/accessTarget";
import { DeclineReason } from "../components/requests/DeclineReason";
import { declineReasonText } from "../components/requests/reasonText";
import { AcceptImprovement, ReferImprovement } from "../components/requests/ImprovementRequest";
import { useImprovementFields } from "../components/requests/useImprovementFields";
import {
  IMPROVEMENT,
  sendDraft,
  setRequestKind,
  type ImprovementNote,
  type ImprovementPayload,
  type LinkedChange,
} from "../api/improvementRequests";
import { RequestAccessModal } from "../components/requests/RequestAccessModal";
import { RoleBreadth } from "../components/requests/RoleBreadth";
import { MySuggestions } from "./requests/MySuggestions";
import { RequestAccessButton } from "./requests/RequestAccessButton";
import { changesTables } from "../api/servedTables";

const API_BASE = import.meta.env.VITE_API_BASE || "";

interface CreationRequest {
  id: number;
  request_type: string;
  capability: string;
  payload: Record<string, unknown> | ImprovementPayload;
  requested_by: string | null;
  status: string;
  rejection_reason: string | null;
  resolved_by: string | null;
  created_at: string;
  resolved_at: string | null;
  approvals: { approver: string; approved_at: string }[];
  required_approvals: number;
  // REQ-1948: the domains a relationship request touches, the ones no approver has reached yet,
  // and whether this user is one of those who may decide it.
  domains: string[];
  waiting_on: string[];
  can_decide: boolean;
  // Why this user's approval would be refused (the server's own refusal), or null when it counts.
  approve_refusal: ServerMessageShape | null;
  // Its author may take a pending request back (not a relationship request's).
  can_withdraw: boolean;
  // REQ-2340: how far the roles a pending column request names reach, for its decider.
  breadth?: Breadth[];
  // REQ-2467: an improvement request's thread, the changes it was accepted with, and how many
  // pending requests about the same object its decider has.
  notes: ImprovementNote[];
  changes: LinkedChange[];
  similar?: number;
}

type Improvement = CreationRequest & { payload: ImprovementPayload };
const isImprovement = (r: CreationRequest): r is Improvement => r.request_type === IMPROVEMENT;
// Written by an MCP client for its person, who has not sent it.
const isDraft = (r: CreationRequest) => isImprovement(r) && r.status === "held";
// What the row says a request is about: an improvement's object, else its first words.
const aboutOf = (r: CreationRequest) =>
  isImprovement(r) ? (r.payload.object?.name ?? r.payload.text) : null;
// Declined in free words, and taken back without a reason.
const isPersonal = (r: CreationRequest) => isAccess(r) || isImprovement(r);

// REQ-2340: a role or column request, declined in words and withdrawn without a reason.
const isAccess = (r: CreationRequest) => r.request_type === "role" || r.request_type === "columns";

// A held request is still open: it waits for the role it was sent with.
const OPEN = ["pending", "held"];
const isOpen = (r: CreationRequest) => OPEN.includes(r.status);

function errorText(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

async function apiFetch(path: string, opts?: RequestInit) {
  const resp = await fetch(`${API_BASE}${path}`, opts);
  if (!resp.ok) {
    const body = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(serverMessage(body, requestFailed("Request", resp.status)));
  }
  return resp.json();
}

async function fetchRequests(statuses: string[] = []): Promise<CreationRequest[]> {
  const qs = statuses.length > 0 ? `?${statuses.map((s) => `status=${s}`).join("&")}` : "";
  return apiFetch(`/admin/creation-requests${qs}`);
}

async function fetchRejectionReasons(): Promise<Record<string, string[]>> {
  return apiFetch("/admin/creation-requests/rejection-reasons");
}

async function apiApprove(id: number): Promise<CreationRequest> {
  return changesTables(apiFetch(`/admin/creation-requests/${id}/approve`, { method: "POST" }));
}

async function apiExecute(id: number): Promise<{ status: string }> {
  return changesTables(apiFetch(`/admin/creation-requests/${id}/execute`, { method: "POST" }));
}

async function apiReject(id: number, reason: string): Promise<{ status: string }> {
  return apiFetch(`/admin/creation-requests/${id}/reject`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ reason }),
  });
}

const REQUEST_TABS = ["pending", "resolved", "suggestions"] as const;

export function RequestsPage() {
  const { t } = useTranslation();
  // REQ-2216: the org's delivery setting is the org administrators' (org_settings).
  const { capabilities } = useAuth();
  const canSetDelivery = capabilities?.includes("org_settings") ?? false;
  const [tab, setTab] = useRememberedChoice("filter.requests.tab", REQUEST_TABS, "pending");
  const [rows, setRows] = useState<CreationRequest[]>([]);
  const [reasons, setReasons] = useState<Record<string, string[]>>({});
  const [error, setError] = useState<string | null>(null);
  const [chosenRejectId, setChosenRejectId] = useState<number | null>(null);
  const [rejectReason, setRejectReason] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [search, setSearch] = useUrlFilter();
  const [loaded, setLoaded] = useState(false);
  // REQ-2277 rule 9: a request is open only while the list -- its tab's, under the search -- shows
  // its row.
  const tabOf = (r: CreationRequest) => (isOpen(r) ? "pending" : "resolved");
  // The requests behind the "My suggestions" tab are the pending ones.
  const listTab = tab === "resolved" ? "resolved" : "pending";
  const improvementFields = useImprovementFields();
  const [accepting, setAccepting] = useState<number | null>(null);
  const [referring, setReferring] = useState<number | null>(null);
  const [access, setAccess] = useState<AccessTarget | null>(null);
  const tabLabel = (which: "pending" | "resolved") =>
    t(which === "pending" ? "requestsPage.tabPending" : "requestsPage.tabResolved");
  const narrowings: (Narrowing<CreationRequest> | null)[] = [
    {
      hides: (r) => tabOf(r) !== listTab,
      reason: () => t("detailInList.byTab", { tab: tabLabel(listTab) }),
      action: (r) => t("detailInList.openTab", { tab: tabLabel(tabOf(r)) }),
      bringIn: (r) => setTab(tabOf(r)),
    },
    searchNarrowing<CreationRequest>(
      t,
      search,
      () => setSearch(""),
      // Every text a request's row shows.
      (r) => [
        String(r.id),
        r.request_type,
        aboutOf(r),
        r.requested_by,
        new Date(r.created_at).toLocaleString(),
        `${r.approvals.length} / ${r.required_approvals}`,
        r.waiting_on.join(", "),
        r.status,
        declineReasonText(t, r.rejection_reason),
      ],
    ),
  ];
  const detail = useRememberedDetail(
    "requests",
    detailListOf(
      t,
      loaded ? rows : null,
      (r) => String(r.id),
      (r) => `#${r.id} ${r.request_type}`,
      narrowings,
    ),
  );
  const reasonRequired = useRequiredFields({ reason: rejectReason });
  const openRow = rows.find((r) => String(r.id) === detail.id) ?? null;

  // REQ-1022: a request notice's approve and deny links open the request's panel with `decide`
  // naming the decision. The link decides nothing: approve puts the Approve button under the
  // reader's hand; deny opens the rejection, which asks its reason, until it is confirmed or
  // cancelled. A link to a request the reader may not decide opens only the panel.
  const [searchParams, setSearchParams] = useSearchParams();
  const decide = searchParams.get("decide");
  const decidable = openRow !== null && openRow.status === "pending" && openRow.can_decide;
  const clearDecide = () =>
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        next.delete("decide");
        return next;
      },
      { replace: true },
    );
  const rejectingId = chosenRejectId ?? (decide === "reject" && decidable ? openRow.id : null);
  const endRejecting = () => {
    setChosenRejectId(null);
    setRejectReason(null);
    if (decide !== null) clearDecide();
  };
  // The panel's actions are drawn into its action slot a render after the panel opens, so the
  // Approve button is focused as it mounts (approveMounted), after the panel has taken the focus.
  const focusApproveOf = useRef<number | null>(null);
  const approveMounted = (id: number) => (button: HTMLButtonElement | null) => {
    if (button === null || focusApproveOf.current !== id) return;
    focusApproveOf.current = null;
    button.focus();
  };
  useEffect(() => {
    if (openRow === null || decide === null) return;
    if (decide === "reject" && decidable) return;
    if (decide === "approve" && decidable) focusApproveOf.current = openRow.id;
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        next.delete("decide");
        return next;
      },
      { replace: true },
    );
  }, [decide, decidable, openRow, setSearchParams]);

  const REASON_LABELS: Record<string, string> = {
    duplicate: t("requestsPage.reasonDuplicate"),
    incorrect_join_columns: t("requestsPage.reasonIncorrectJoinColumns"),
    wrong_cardinality: t("requestsPage.reasonWrongCardinality"),
    source_not_registered: t("requestsPage.reasonSourceNotRegistered"),
    insufficient_detail: t("requestsPage.reasonInsufficientDetail"),
    query_invalid: t("requestsPage.reasonQueryInvalid"),
    governance_violation: t("requestsPage.reasonGovernanceViolation"),
    out_of_scope: t("requestsPage.reasonOutOfScope"),
    endpoint_unreachable: t("requestsPage.reasonEndpointUnreachable"),
    schema_mismatch: t("requestsPage.reasonSchemaMismatch"),
  };

  const load = (status: "pending" | "resolved") => {
    fetchRequests(status === "pending" ? OPEN : [])
      .then((data) => {
        setRows(status === "resolved" ? data.filter((r) => !isOpen(r)) : data);
        setLoaded(true);
      })
      .catch((e) => setError(errorText(e)));
  };

  useEffect(() => {
    load(listTab);
    fetchRejectionReasons()
      .then(setReasons)
      .catch((e) => setError(errorText(e)));
  }, [listTab]);

  const answer = async (send: () => Promise<unknown>) => {
    setBusy(true);
    setError(null);
    try {
      await send();
      load(listTab);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  };

  const doApprove = (id: number) => answer(() => apiApprove(id));

  const doExecute = async (id: number) => {
    setBusy(true);
    setError(null);
    try {
      await apiExecute(id);
      load(listTab);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  };

  const doReject = async () => {
    if (rejectingId === null || !reasonRequired.validate() || !rejectReason) return;
    await decline(rejectingId, rejectReason);
  };

  const decline = async (id: number, reason: string) => {
    setBusy(true);
    setError(null);
    try {
      await apiReject(id, reason);
      endRejecting();
      load(listTab);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  };

  const filtered = shownBy(rows, narrowings);
  // REQ-1940: sort and group are the shared list mechanism.
  const requestColumns: ListColumn<CreationRequest>[] = [
    { key: "id", label: t("requestsPage.colId"), sortValue: (r) => r.id },
    {
      key: "type",
      label: t("requestsPage.colType"),
      sortValue: (r) => r.request_type,
      groupValue: (r) => r.request_type,
    },
    {
      key: "requester",
      label: t("requestsPage.colRequester"),
      sortValue: (r) => r.requested_by ?? t("requestsPage.none"),
      groupValue: (r) => r.requested_by ?? t("requestsPage.none"),
    },
    {
      key: "submitted",
      label: t("requestsPage.colSubmitted"),
      sortValue: (r) => new Date(r.created_at).getTime(),
    },
    {
      key: "approvals",
      label: t("requestsPage.colApprovals"),
      sortValue: (r) => r.approvals.length,
    },
    {
      key: "waiting",
      label: t("requestsPage.colWaitingOn"),
      sortValue: (r) => r.waiting_on.join(", "),
    },
    {
      key: "status",
      label: t("requestsPage.colStatus"),
      sortValue: (r) => r.status,
      groupValue: (r) => r.status,
    },
    {
      key: "reason",
      label: t("requestsPage.colReason"),
      sortValue: (r) => declineReasonText(t, r.rejection_reason) ?? t("requestsPage.none"),
    },
  ];
  const sortGroup = useListSortGroup(filtered, requestColumns, "requests");

  const rejectingRequest = rows.find((r) => r.id === rejectingId);
  const reasonOptions = (reasons[rejectingRequest?.request_type ?? ""] ?? []).map((r) => ({
    value: r,
    label: REASON_LABELS[r] ?? r,
  }));

  const statusColor = (status: string) =>
    status === "pending" ? "yellow" : status === "approved" ? "green" : "gray";

  /** What the user may do with a request: decide it, take it back, or read why neither. */
  const actions = (row: CreationRequest) => (
    <>
      {row.status === "pending" && !row.can_decide && row.approve_refusal && (
        <Text size="xs" c="dimmed" data-testid={`requests-cannot-${row.id}`}>
          {serverMessage(row.approve_refusal, "")}
        </Text>
      )}
      {isOpen(row) && !row.can_decide && row.can_withdraw && (
        <PanelActions>
          <fieldset className="panel-action-set">
            {isDraft(row) && (
              <Button
                onClick={() => void answer(() => sendDraft(row.id))}
                disabled={busy}
                data-changes="true"
                data-testid={`requests-send-${row.id}`}
              >
                {t("accessRequests.send")}
              </Button>
            )}
            <Button
              data-changes="true"
              onClick={() => {
                // A person's own request is simply taken back; the server records that it was.
                if (isPersonal(row)) void decline(row.id, "withdrawn");
                else {
                  setChosenRejectId(row.id);
                  setRejectReason(null);
                }
              }}
              disabled={busy}
              data-testid={`requests-withdraw-${row.id}`}
            >
              {t(isPersonal(row) ? "accessRequests.withdraw" : "requestsPage.reject")}
            </Button>
          </fieldset>
        </PanelActions>
      )}
      {row.status === "pending" && row.can_decide && (
        <PanelActions>
          <fieldset className="panel-action-set">
            <Group gap="xs" wrap="nowrap">
              {/* A disabled button takes no pointer, so the hint hangs on a wrapper around it; the
                  reason is also the button's description, for a screen reader. */}
              <Tip
                text={row.approve_refusal ? serverMessage(row.approve_refusal, "") : undefined}
                named
              >
                <span style={{ display: "inline-flex" }}>
                  <Button
                    data-changes="true"
                    ref={approveMounted(row.id)}
                    onClick={() => (isImprovement(row) ? setAccepting(row.id) : doApprove(row.id))}
                    disabled={busy || row.approve_refusal !== null}
                    aria-describedby={
                      row.approve_refusal ? `requests-approve-why-${row.id}` : undefined
                    }
                    data-testid={`requests-approve-${row.id}`}
                  >
                    {t(isImprovement(row) ? "improvementRequests.accept" : "requestsPage.approve")}
                  </Button>
                  {row.approve_refusal && (
                    <VisuallyHidden id={`requests-approve-why-${row.id}`}>
                      {serverMessage(row.approve_refusal, "")}
                    </VisuallyHidden>
                  )}
                </span>
              </Tip>
              {isImprovement(row) && (
                <Button
                  onClick={() => setReferring(row.id)}
                  disabled={busy}
                  data-testid={`requests-refer-${row.id}`}
                >
                  {t("improvementRequests.refer")}
                </Button>
              )}
              {/* Executing only retries a creation that failed when the last approval was
                  given: it is offered once the approvals are in. */}
              {row.approvals.length >= row.required_approvals && row.waiting_on.length === 0 && (
                <Button
                  onClick={() => doExecute(row.id)}
                  disabled={busy}
                  data-changes="true"
                  data-testid={`requests-execute-${row.id}`}
                >
                  {t("requestsPage.execute")}
                </Button>
              )}
              <Button
                onClick={() => {
                  setChosenRejectId(row.id);
                  setRejectReason(null);
                }}
                disabled={busy}
                data-testid={`requests-reject-${row.id}`}
              >
                {t(isImprovement(row) ? "improvementRequests.decline" : "requestsPage.reject")}
              </Button>
            </Group>
          </fieldset>
        </PanelActions>
      )}
      {row.rejection_reason === ROLE_TOO_BROAD &&
        row.request_type === "columns" &&
        !row.can_decide && (
          <PanelActions>
            <fieldset className="panel-action-set">
              <Button
                onClick={() =>
                  narrowerRoleOfRequest(row.id).then(
                    (draft) => setAccess(narrowerTarget(draft)),
                    (e: unknown) => setError(errorText(e)),
                  )
                }
                data-testid={`requests-narrower-${row.id}`}
              >
                {t("accessRequests.narrower")}
              </Button>
            </fieldset>
          </PanelActions>
        )}
    </>
  );

  // REQ-2516: what a request to materialize a view asks, and where the right to is needed.
  const materializeFields = (row: CreationRequest) => {
    if (row.request_type !== "materialized_view") return [];
    const asked = (row.payload as Record<string, unknown>)._asked as string;
    return [
      { label: t("materializeRequest.asks"), value: t(`materializeRequest.${asked}`) },
      { label: t("materializeRequest.domains"), value: domainNames(row.domains) },
    ];
  };

  const payloadField = (row: CreationRequest) => ({
    label: t("requestsPage.colPayload"),
    value: (
      <pre
        style={{ fontSize: "0.75rem", whiteSpace: "pre-wrap", margin: 0 }}
        data-testid={`request-payload-${row.id}`}
      >
        {JSON.stringify(row.payload, null, 2)}
      </pre>
    ),
  });

  const requestView = (row: CreationRequest) => (
    <Stack gap="sm" data-testid={`request-detail-${row.id}`}>
      {actions(row)}
      <DetailFields
        testId={`request-read-${row.id}`}
        fields={[
          { label: t("requestsPage.colId"), value: String(row.id) },
          { label: t("requestsPage.colType"), value: row.request_type },
          { label: t("requestsPage.colRequester"), value: row.requested_by },
          {
            label: t("requestsPage.colSubmitted"),
            value: new Date(row.created_at).toLocaleString(),
          },
          {
            label: t("requestsPage.colApprovals"),
            value: `${row.approvals.length} / ${row.required_approvals}`,
          },
          {
            label: t("requestsPage.colWaitingOn"),
            value: row.waiting_on.length > 0 ? row.waiting_on.join(", ") : null,
          },
          {
            label: t("requestsPage.colStatus"),
            value: (
              <Badge color={statusColor(row.status)} variant="light">
                {row.status}
              </Badge>
            ),
          },
          {
            label: t("requestsPage.colReason"),
            value: declineReasonText(t, row.rejection_reason),
          },
          ...(row.breadth ?? []).map((b) => ({
            label: t("accessRequests.breadth"),
            value: <RoleBreadth breadth={b} testId={`request-${row.id}-breadth-${b.role_id}`} />,
          })),
          ...(isImprovement(row)
            ? improvementFields(
                row,
                row.status === "pending" && row.can_decide
                  ? (kind) => void answer(() => setRequestKind(row.id, kind))
                  : null,
              )
            : [...materializeFields(row), payloadField(row)]),
        ]}
      />
    </Stack>
  );

  return (
    <Stack gap="md" className="page">
      <div className="page-header" style={{ marginBottom: 0 }}>
        <PageTitle icon={ListOrdered}>{t("requestsPage.title")}</PageTitle>
        <FilterInput
          value={search}
          onChange={(v) => {
            setSearch(v);
          }}
          placeholder={t("requestsPage.filterPlaceholder")}
        />
        <RequestAccessButton onSent={() => load(listTab)} />
      </div>
      <Tabs
        value={tab}
        onChange={(v) => {
          setTab((v as (typeof REQUEST_TABS)[number] | null) ?? "pending");
        }}
      >
        <Tabs.List>
          <Tabs.Tab value="pending" data-testid="requests-tab-pending">
            {t("requestsPage.tabPending")}
          </Tabs.Tab>
          <Tabs.Tab value="resolved" data-testid="requests-tab-resolved">
            {t("requestsPage.tabResolved")}
          </Tabs.Tab>
          <Tabs.Tab value="suggestions" data-testid="requests-tab-suggestions">
            {t("accessRequests.tabSuggestions")}
          </Tabs.Tab>
        </Tabs.List>
      </Tabs>

      {canSetDelivery && <RequestDeliverySetting onError={setError} />}

      {error && (
        <Alert color="red" variant="light" data-testid="requests-error">
          {error}
        </Alert>
      )}

      <ModalLayout
        opened={rejectingId !== null}
        onClose={() => {
          endRejecting();
        }}
        title={t("requestsPage.rejectTitle", { id: rejectingId })}
      >
        <FormLayout>
          {rejectingRequest && isPersonal(rejectingRequest) ? (
            <DeclineReason
              label={t("requestsPage.reasonLabel")}
              value={rejectReason ?? ""}
              onChange={setRejectReason}
              offerTooBroad={rejectingRequest.request_type === "columns"}
              error={reasonRequired.field("reason").error}
              testId="requests-reject-reason"
            />
          ) : (
            <FormField size="long">
              <Select
                label={t("requestsPage.reasonLabel")}
                placeholder={t("requestsPage.reasonPlaceholder")}
                data={reasonOptions}
                value={rejectReason}
                onChange={setRejectReason}
                data-testid="requests-reject-reason"
                {...reasonRequired.field("reason")}
              />
            </FormField>
          )}
          <FormFooter
            onCancel={() => {
              endRejecting();
            }}
            action={
              <Button
                data-changes="true"
                onClick={doReject}
                loading={busy}
                data-testid="requests-reject-confirm"
              >
                {t("requestsPage.confirm")}
              </Button>
            }
          />
        </FormLayout>
      </ModalLayout>

      <AcceptImprovement
        id={accepting}
        onClose={() => setAccepting(null)}
        onDone={() => {
          setAccepting(null);
          load(listTab);
        }}
      />
      <ReferImprovement
        id={referring}
        onClose={() => setReferring(null)}
        onDone={() => {
          setReferring(null);
          load(listTab);
        }}
      />

      <RequestAccessModal
        target={access}
        onClose={() => setAccess(null)}
        onSent={() => load(listTab)}
      />

      {tab === "suggestions" ? (
        <MySuggestions onError={setError} />
      ) : (
        <SplitPane
          outOfList={detail.outOfList}
          testId="requests-split"
          storageKey="provisa.requests.detailWidth"
          title={openRow !== null ? t("requestsPage.panelTitle", { id: openRow.id }) : ""}
          onClose={() => detail.close()}
          labels={{
            panel: t("requestsPage.panelLabel"),
            resize: t("tablesPage.resizeDetail"),
            expand: t("tablesPage.expandDetail"),
            restore: t("tablesPage.restoreDetail"),
            close: t("tablesPage.closeDetail"),
            backToList: t("tablesPage.backToList"),
          }}
          list={
            <>
              <ListTable minWidth={800} testId="requests-list">
                <ListHead
                  columns={[
                    { col: "id" },
                    { col: "type" },
                    { col: "requester" },
                    { col: "submitted" },
                    { col: "approvals" },
                    { col: "waiting" },
                    { col: "status" },
                    { col: "reason" },
                  ]}
                  sortGroup={sortGroup}
                />
                <Table.Tbody>
                  {filtered.length === 0 && (
                    <ListEmpty colSpan={8} testId="requests-empty">
                      {search
                        ? t("requestsPage.emptyFiltered", { tab: listTab })
                        : t("requestsPage.empty", { tab: listTab })}
                    </ListEmpty>
                  )}
                  {filtered.length > 0 && (
                    <ListItems
                      state={sortGroup}
                      colSpan={8}
                      rowKey={(row) => row.id}
                      render={(row) => (
                        <ListRow
                          testId={`request-row-${row.id}`}
                          selected={String(row.id) === detail.id}
                          onClick={() => {
                            if (detail.id === String(row.id)) detail.close();
                            else detail.open(String(row.id));
                          }}
                        >
                          <Table.Td>{row.id}</Table.Td>
                          <Table.Td>
                            {row.request_type}
                            {aboutOf(row) !== null && (
                              <Text
                                size="xs"
                                c="dimmed"
                                lineClamp={1}
                                data-testid={`request-about-${row.id}`}
                              >
                                {aboutOf(row)}
                              </Text>
                            )}
                            {row.similar !== undefined && row.similar > 1 && (
                              <Text size="xs" data-testid={`request-similar-${row.id}`}>
                                {t("improvementRequests.similar", { count: row.similar })}
                              </Text>
                            )}
                          </Table.Td>
                          <Table.Td>{row.requested_by ?? t("requestsPage.none")}</Table.Td>
                          <Table.Td>
                            <RelativeTime
                              value={row.created_at}
                              testId={`request-submitted-${row.id}`}
                            />
                          </Table.Td>
                          <Table.Td>
                            {row.approvals.length} / {row.required_approvals}
                          </Table.Td>
                          <Table.Td data-testid={`requests-waiting-${row.id}`}>
                            {row.waiting_on.length > 0
                              ? row.waiting_on.join(", ")
                              : t("requestsPage.none")}
                          </Table.Td>
                          <Table.Td>
                            <Badge color={statusColor(row.status)} variant="light">
                              {row.status}
                            </Badge>
                          </Table.Td>
                          <Table.Td>
                            {declineReasonText(t, row.rejection_reason) ?? t("requestsPage.none")}
                          </Table.Td>
                        </ListRow>
                      )}
                    />
                  )}
                </Table.Tbody>
              </ListTable>
              <ListPager state={sortGroup} />
            </>
          }
        >
          {openRow !== null ? requestView(openRow) : null}
        </SplitPane>
      )}
    </Stack>
  );
}
