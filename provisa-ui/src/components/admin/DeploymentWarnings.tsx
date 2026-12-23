// Copyright (c) 2026 Kenneth Stott
// Canary: 8e3f6a21-5c4d-4b7e-9f10-2a6d8c3e4b57
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The standing warnings /health carries, on the admin overview, shown to those who can act on them:
// the holders of cross_org.
//   REQ-2291 (REQ-1299): while exactly one platform administrator exists, the risk and the
//   two-step fix (invite into root, then assign).
//   REQ-2410: while the audit store does not take records, whether queries run without one (Best
//   effort) or are refused (Guaranteed); and while records a stopping server kept cannot be entered.

import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Alert } from "@mantine/core";
import { TriangleAlert } from "lucide-react";
import { fetchDeploymentWarnings, type DeploymentWarning } from "../../api/admin";
import { useAuth } from "../../context/AuthContext";

/** Each warning by the code /health gives it (provisa/core/platform_admins.py,
 *  provisa/audit/alerts.py). */
const WARNINGS = [
  {
    code: "audit_store_down",
    color: "red",
    title: "systemHealth.auditStoreDownTitle",
    body: "systemHealth.auditStoreDownBody",
    testId: "audit-store-down-warning",
  },
  {
    code: "audit_records_missing",
    color: "red",
    title: "systemHealth.auditMissingTitle",
    body: "systemHealth.auditMissingBody",
    testId: "audit-records-missing-warning",
  },
  {
    code: "audit_kept_records",
    color: "red",
    title: "systemHealth.auditKeptTitle",
    body: "systemHealth.auditKeptBody",
    testId: "audit-kept-records-warning",
  },
  {
    code: "single_platform_admin",
    color: "yellow",
    title: "systemHealth.singleAdminTitle",
    body: "systemHealth.singleAdminBody",
    testId: "single-platform-admin-warning",
  },
];

export function DeploymentWarnings() {
  const { t } = useTranslation();
  const { capabilities } = useAuth();
  const canAct = capabilities.includes("cross_org");
  const [warnings, setWarnings] = useState<DeploymentWarning[] | null>(null);

  useEffect(() => {
    if (!canAct) return;
    fetchDeploymentWarnings().then(setWarnings);
  }, [canAct]);

  if (!canAct || warnings === null) return null;
  return (
    <>
      {WARNINGS.filter(({ code }) => warnings.some((w) => w.code === code)).map((warning) => (
        <Alert
          key={warning.code}
          color={warning.color}
          icon={<TriangleAlert size={16} />}
          title={t(warning.title)}
          data-testid={warning.testId}
        >
          {t(warning.body)}
        </Alert>
      ))}
    </>
  );
}
