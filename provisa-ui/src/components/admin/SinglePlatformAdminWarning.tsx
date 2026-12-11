// Copyright (c) 2026 Kenneth Stott
// Canary: 8e3f6a21-5c4d-4b7e-9f10-2a6d8c3e4b57
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2291 (REQ-1299): while exactly one platform administrator exists, the admin overview carries
// a standing warning naming the risk and the two-step fix (invite into root, then assign). It is
// the warning /health carries, shown to those who can act on it: the holders of cross_org.

import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Alert } from "@mantine/core";
import { TriangleAlert } from "lucide-react";
import { fetchDeploymentWarnings, type DeploymentWarning } from "../../api/admin";
import { useAuth } from "../../context/AuthContext";

/** The code /health gives the single-administrator warning (provisa/core/platform_admins.py). */
export const SINGLE_PLATFORM_ADMIN = "single_platform_admin";

export function SinglePlatformAdminWarning() {
  const { t } = useTranslation();
  const { capabilities } = useAuth();
  const canAct = capabilities.includes("cross_org");
  const [warnings, setWarnings] = useState<DeploymentWarning[] | null>(null);

  useEffect(() => {
    if (!canAct) return;
    fetchDeploymentWarnings().then(setWarnings);
  }, [canAct]);

  if (!canAct || warnings === null) return null;
  if (!warnings.some((w) => w.code === SINGLE_PLATFORM_ADMIN)) return null;
  return (
    <Alert
      color="yellow"
      icon={<TriangleAlert size={16} />}
      title={t("systemHealth.singleAdminTitle")}
      data-testid="single-platform-admin-warning"
    >
      {t("systemHealth.singleAdminBody")}
    </Alert>
  );
}
