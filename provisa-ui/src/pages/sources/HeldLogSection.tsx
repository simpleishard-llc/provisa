// Copyright (c) 2026 Kenneth Stott
// Canary: 3a7f51c8-d20e-4b69-93c4-58e6b1d07fa2
//
// This source code is licensed under the Business Source License 1.1

// REQ-2451: the Settings section of a source that keeps a log Provisa reads: the log it holds.

import { FormSection } from "../../components/form/FormLayout";
import { HeldLogFields } from "./HeldLogFields";
import { holdsLog } from "./heldLog";
import type { SourceFormState } from "./SourceFormFields";

export function HeldLogSection({
  form,
  setForm,
  sourceId,
  onLogAttached,
}: {
  form: SourceFormState;
  setForm: (form: SourceFormState) => void;
  sourceId: string | null;
  onLogAttached: () => void;
}) {
  if (!holdsLog(form.type)) return null;
  return (
    <FormSection id="settings">
      <HeldLogFields
        type={form.type}
        sourceId={sourceId}
        log={form.log ?? {}}
        setLog={(log) => setForm({ ...form, log })}
        onAttached={onLogAttached}
      />
    </FormSection>
  );
}
