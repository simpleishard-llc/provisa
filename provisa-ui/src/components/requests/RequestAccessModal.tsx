// Copyright (c) 2026 Kenneth Stott
// Canary: 08385f64-303f-4433-9d46-f6f77825dd59
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2340: one form asks for columns, for roles the requester holds or for one new role. A new
// role's columns are held until the role is approved, then go to their domains' data stewards.

import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Button, List, Textarea, TextInput } from "@mantine/core";
import { requestAccess, type ColumnRef, type RaisedRequest } from "../../api/accessRequests";
import { useAuth } from "../../context/AuthContext";
import { FormField, FormFooter, FormLayout } from "../form/FormLayout";
import { useRequiredFields } from "../form/useRequiredFields";
import { ModalLayout } from "../modal/ModalLayout";
import { DataMultiSelect as MultiSelect, Select } from "../Select";
import type { AccessTarget } from "./accessTarget";

const nameOf = (c: ColumnRef) => `${c.domain_id}.${c.table_name}.${c.column_name}`;

export function RequestAccessModal({
  target,
  onClose,
  onSent,
}: {
  target: AccessTarget | null;
  onClose: () => void;
  onSent?: () => void;
}) {
  const { t } = useTranslation();
  return (
    <ModalLayout
      opened={target !== null}
      onClose={onClose}
      title={t("accessRequests.title")}
      data-testid="request-access-modal"
    >
      {target && (
        <RequestAccessForm
          key={target.columns.map(nameOf).join(" ")}
          target={target}
          onClose={onClose}
          onSent={onSent}
        />
      )}
    </ModalLayout>
  );
}

function RequestAccessForm({
  target,
  onClose,
  onSent,
}: {
  target: AccessTarget;
  onClose: () => void;
  onSent?: () => void;
}) {
  const { t } = useTranslation();
  const { availableRoles } = useAuth();
  const [columns, setColumns] = useState(target.columns.map(nameOf));
  const [forWhom, setForWhom] = useState<"held" | "new">(target.narrower ? "new" : "held");
  const [roles, setRoles] = useState<string[]>([]);
  const [newRole, setNewRole] = useState(target.narrower?.new_role ?? "");
  const [reason, setReason] = useState(target.narrower?.reason ?? "");
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [sent, setSent] = useState<RaisedRequest[] | null>(null);
  const isNew = forWhom === "new";
  // A new role may be asked for alone; a role already held is asked more columns for.
  const required = useRequiredFields<"columns" | "roles" | "newRole" | "reason">(
    isNew ? { newRole, reason } : { columns, roles, reason },
  );
  const submit = () => {
    if (!required.validate()) return;
    setSending(true);
    setError(null);
    requestAccess({
      reason: reason.trim(),
      ...(isNew ? { new_role: newRole.trim() } : { roles }),
      columns: target.options.filter((c) => columns.includes(nameOf(c))),
      ...(target.fromBid === undefined ? {} : { from_bid: target.fromBid }),
    })
      .then(
        (raised) => {
          setSent(raised);
          onSent?.();
        },
        (e: unknown) => setError(e instanceof Error ? e.message : String(e)),
      )
      .finally(() => setSending(false));
  };
  if (sent) {
    return (
      <FormLayout>
        <FormField size="full">
          <List size="sm" data-testid="request-access-sent">
            {sent.map((r) => (
              <List.Item key={r.id}>
                {r.request_type === "role"
                  ? t("accessRequests.sentRole", { id: r.id })
                  : t(
                      r.status === "held"
                        ? "accessRequests.sentHeld"
                        : "accessRequests.sentColumns",
                      {
                        id: r.id,
                        domain: r.payload.domain_id,
                      },
                    )}
              </List.Item>
            ))}
          </List>
        </FormField>
        <FormFooter
          action={
            <Button onClick={onClose} data-testid="request-access-close">
              {t("accessRequests.close")}
            </Button>
          }
        />
      </FormLayout>
    );
  }
  return (
    <FormLayout>
      <FormField size="long">
        <MultiSelect
          label={t("accessRequests.columns")}
          {...(isNew ? {} : required.field("columns"))}
          data={target.options.map(nameOf)}
          value={columns}
          onChange={setColumns}
          searchable
          data-testid="request-access-columns"
        />
      </FormField>
      <FormField size="medium">
        <Select
          label={t("accessRequests.forWhom")}
          allowDeselect={false}
          data={[
            { value: "held", label: t("accessRequests.heldRoles") },
            { value: "new", label: t("accessRequests.newRole") },
          ]}
          value={forWhom}
          onChange={(v) => setForWhom(v as "held" | "new")}
          data-testid="request-access-for"
        />
      </FormField>
      {isNew ? (
        <FormField
          size="long"
          help={t("accessRequests.newRoleHint")}
          docs="data-products/#role-and-column-requests"
        >
          <TextInput
            label={t("accessRequests.newRoleName")}
            {...required.field("newRole")}
            value={newRole}
            onChange={(e) => setNewRole(e.currentTarget.value)}
            data-testid="request-access-new-role"
          />
        </FormField>
      ) : (
        <FormField size="long">
          <MultiSelect
            label={t("accessRequests.roles")}
            {...required.field("roles")}
            data={availableRoles.map((r) => r.id)}
            value={roles}
            onChange={setRoles}
            searchable
            data-testid="request-access-roles"
          />
        </FormField>
      )}
      <FormField size="full">
        <Textarea
          label={t("accessRequests.reason")}
          {...required.field("reason")}
          autosize
          minRows={2}
          value={reason}
          onChange={(e) => setReason(e.currentTarget.value)}
          data-testid="request-access-reason"
        />
      </FormField>
      <FormFooter
        onCancel={onClose}
        problem={error}
        action={
          <Button
            onClick={submit}
            loading={sending}
            data-changes="true"
            data-testid="request-access-send"
          >
            {t("accessRequests.send")}
          </Button>
        }
      />
    </FormLayout>
  );
}
