// Copyright (c) 2026 Kenneth Stott
// Canary: b1965c8c-4949-4f00-9cff-2d9c1813f51f
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2516: materializing a view is a right of its own. A form that would save a materialized view
// says, before the save, that it becomes a request, wherever the server says it would.

import { Alert } from "@mantine/core";
import { useDebouncedValue } from "@mantine/hooks";
import { useTranslation } from "react-i18next";
import {
  useMaterializeBecomesRequest,
  type MaterializedViewDraft,
} from "../../hooks/useMaterializeBecomesRequest";

export function MaterializeRequestAlert() {
  const { t } = useTranslation();
  return (
    <Alert color="yellow" data-testid="materialize-request-notice">
      {t("materializeRequest.notice")}
    </Alert>
  );
}

/** The notice for ``view``, the materialized view a form would save; null while there is none. */
export function MaterializeRequestNotice({ view }: { view: MaterializedViewDraft | null }) {
  return view === null ? null : <AskedNotice view={view} />;
}

function AskedNotice({ view }: { view: MaterializedViewDraft }) {
  // Asked once the typing stops, not at every key.
  const [asked] = useDebouncedValue(view, 250);
  const { becomesRequest, problem } = useMaterializeBecomesRequest(asked);
  if (problem !== null)
    return (
      <Alert color="red" data-testid="materialize-request-problem">
        {problem}
      </Alert>
    );
  return becomesRequest ? <MaterializeRequestAlert /> : null;
}
