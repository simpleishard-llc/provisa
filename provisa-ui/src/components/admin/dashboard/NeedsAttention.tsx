// Copyright (c) 2026 Kenneth Stott
// Canary: 8e3f6a21-5c4d-4b7e-9f10-2a6d8c3e4b57
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2428 (1): the Admin Dashboard's Needs attention section, one item per open problem with the
// action that resolves it. Absent when nothing needs attention.
//
// The standing warnings /health carries, shown to those who can act on them: the holders of
// cross_org.
//   REQ-2291 (REQ-1299): while exactly one platform administrator exists, the risk and the
//   two-step fix (invite into root, then assign), with Add an admin.
//   REQ-2410: while the audit store does not take records, whether queries run without one (Best
//   effort) or are refused (Guaranteed); and while records a stopping server kept cannot be entered.

import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { Alert, Button, Stack, Title } from "@mantine/core";
import { TriangleAlert } from "lucide-react";
import { fetchDeploymentWarnings, type DeploymentWarning } from "../../../api/admin";
import { useAuth } from "../../../context/AuthContext";

/** Each warning by the code /health gives it (provisa/core/platform_admins.py,
 *  provisa/audit/alerts.py), with the action that resolves it and where that action is. */
const WARNINGS = [
  {
    code: "audit_store_down",
    color: "red",
    title: "systemHealth.auditStoreDownTitle",
    body: "systemHealth.auditStoreDownBody",
    testId: "audit-store-down-warning",
    action: "adminDashboard.openAuditSettings",
    to: "/admin/deployment-settings",
  },
  {
    code: "audit_records_missing",
    color: "red",
    title: "systemHealth.auditMissingTitle",
    body: "systemHealth.auditMissingBody",
    testId: "audit-records-missing-warning",
    action: "adminDashboard.openAuditSettings",
    to: "/admin/deployment-settings",
  },
  {
    code: "audit_kept_records",
    color: "red",
    title: "systemHealth.auditKeptTitle",
    body: "systemHealth.auditKeptBody",
    testId: "audit-kept-records-warning",
    action: "adminDashboard.openAuditSettings",
    to: "/admin/deployment-settings",
  },
  {
    code: "single_platform_admin",
    color: "yellow",
    title: "systemHealth.singleAdminTitle",
    body: "systemHealth.singleAdminBody",
    testId: "single-platform-admin-warning",
    action: "adminDashboard.addAnAdmin",
    // The fix starts by inviting them into the root org, from the orgs list.
    to: "/admin/orgs",
  },
];

export function NeedsAttention() {
  const { t } = useTranslation();
  const { capabilities } = useAuth();
  const canAct = capabilities.includes("cross_org");
  const [warnings, setWarnings] = useState<DeploymentWarning[] | null>(null);

  useEffect(() => {
    if (!canAct) return;
    fetchDeploymentWarnings().then(setWarnings);
  }, [canAct]);

  if (!canAct || warnings === null) return null;
  const open = WARNINGS.filter(({ code }) => warnings.some((w) => w.code === code));
  if (open.length === 0) return null;
  return (
    <Stack gap="sm" data-testid="needs-attention">
      <Title order={3}>{t("adminDashboard.needsAttention")}</Title>
      {open.map((warning) => (
        <Alert
          key={warning.code}
          color={warning.color}
          icon={<TriangleAlert size={16} />}
          title={t(warning.title)}
          data-testid={warning.testId}
        >
          <Stack gap="xs" align="flex-start">
            {t(warning.body)}
            <Button
              component={Link}
              to={warning.to}
              size="xs"
              variant="light"
              color={warning.color}
              data-testid={`${warning.testId}-action`}
            >
              {t(warning.action)}
            </Button>
          </Stack>
        </Alert>
      ))}
    </Stack>
  );
}
