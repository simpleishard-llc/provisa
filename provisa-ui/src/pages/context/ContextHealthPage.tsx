// Copyright (c) 2026 Kenneth Stott
// Canary: 9d3a6f18-2e7c-4b05-a1d9-c84f0e6b7253
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useState } from "react";
import { HeartPulse } from "lucide-react";
import { useTranslation } from "react-i18next";
import { SimpleGrid, Stack } from "@mantine/core";
import { PageTitle } from "../../components/PageTitle";
import { StewardshipSummary } from "../../components/admin/StewardshipSummary";
import { useCapability } from "../../hooks/useCapability";
import {
  ClassificationCard,
  CoverageCard,
  DocumentsCard,
  DriftCard,
  EntitiesCard,
  OversizedBlocksCard,
  SuspiciousRelationshipsCard,
  SyncCard,
  TagsLostCard,
  TermsCard,
  UnresolvableCard,
  VetoesCard,
} from "./ContextHealthCards";
import { CrosswalkRefusalsCard } from "./CrosswalkRefusalsCard";

/** REQ-2259: Context Health, the first page of the Context group -- the steward summary with its
 * bulk approval as the page's one action, and a card per health signal already specified. The
 * Context Sync card is drawn only for a holder of that page's right, which every read behind it
 * asks; the entities card (REQ-2281, keyed entities counted as keyed), the identifier conflicts
 * card (REQ-2373) and the oversized blocks card (REQ-2374) only for an entity steward, and the suspicious relationships card (REQ-2371) for the holder of
 * table_registration, the right a relationship's kind is changed with. The coverage card
 * (REQ-1387, COVERAGE STATES) is drawn for every reader, as the terms card is; its draft-from-
 * description action only for a holder of glossary_rw. Metrics has no card until a
 * health signal is defined. */
export function ContextHealthPage() {
  const { t } = useTranslation();
  const canApprove = useCapability("glossary_rw");
  const readsSync = useCapability("org_settings");
  // REQ-2373: the identifier conflicts are read by an entity steward (entities_router).
  const stewardsEntities = useCapability("table_registration");
  // A bulk approval, or a term drafted from a column's description (REQ-1387), changes the term
  // and coverage counts: the Terms and Coverage cards read them again.
  const [termChanges, setTermChanges] = useState(0);
  return (
    <div className="page" data-testid="context-health">
      <div className="page-header">
        <PageTitle icon={HeartPulse}>{t("navBar.itemContextHealth")}</PageTitle>
      </div>
      <Stack gap="lg">
        <StewardshipSummary canEdit={canApprove} onApproved={() => setTermChanges((n) => n + 1)} />
        <SimpleGrid cols={{ base: 1, sm: 2, xl: 3 }} spacing="md">
          <TermsCard seq={termChanges} />
          <CoverageCard
            canDraft={canApprove}
            seq={termChanges}
            onDrafted={() => setTermChanges((n) => n + 1)}
          />
          <DriftCard />
          <TagsLostCard />
          <ClassificationCard />
          <DocumentsCard />
          {readsSync && <SyncCard />}
          {stewardsEntities && <EntitiesCard />}
          {stewardsEntities && <VetoesCard />}
          {stewardsEntities && <UnresolvableCard />}
          {stewardsEntities && <OversizedBlocksCard />}
          {stewardsEntities && <CrosswalkRefusalsCard />}
          {stewardsEntities && <SuspiciousRelationshipsCard />}
        </SimpleGrid>
      </Stack>
    </div>
  );
}
