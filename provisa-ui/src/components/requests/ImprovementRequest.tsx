// Copyright (c) 2026 Kenneth Stott
// Canary: 20e19a40-3e57-48bc-8a2c-5cfa4527058b
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2467: the two forms a request's decider answers it with: accepted by the changes that fixed
// it, or referred on to another domain's data stewards.

import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button, Checkbox, Text, Textarea } from "@mantine/core";
import {
  acceptRequest,
  ownChanges,
  referRequest,
  type OwnChange,
} from "../../api/improvementRequests";
import { useDomains } from "../../hooks/useAdminQueries";
import { FormChecks, FormField, FormFooter, FormLayout } from "../form/FormLayout";
import { useRequiredFields } from "../form/useRequiredFields";
import { ModalLayout } from "../modal/ModalLayout";
import { RelativeTime } from "../RelativeTime";
import { Select } from "../Select";
import { subject } from "./changeSubject";

const errorText = (e: unknown) => (e instanceof Error ? e.message : String(e));

type Done = { onClose: () => void; onDone: () => void };

/** Accepts a request as made, naming which of the decider's own changes fixed it. */
export function AcceptImprovement({ id, ...rest }: { id: number | null } & Done) {
  const { t } = useTranslation();
  return (
    <ModalLayout
      opened={id !== null}
      onClose={rest.onClose}
      title={t("improvementRequests.acceptTitle", { id })}
      data-testid="improvement-accept-modal"
    >
      {id !== null && <AcceptForm key={id} id={id} {...rest} />}
    </ModalLayout>
  );
}

function AcceptForm({ id, onClose, onDone }: { id: number } & Done) {
  const { t } = useTranslation();
  const [made, setMade] = useState<OwnChange[] | null>(null);
  const [chosen, setChosen] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    ownChanges(id).then(
      (changes) => {
        if (!live) return;
        setMade(changes);
        // Those to what the request is about are the likely ones; the decider corrects it.
        setChosen(changes.filter((c) => c.names).map((c) => c.sha));
      },
      (e: unknown) => live && setError(errorText(e)),
    );
    return () => {
      live = false;
    };
  }, [id]);

  const accept = async () => {
    setBusy(true);
    setError(null);
    try {
      await acceptRequest(id, chosen);
      onDone();
    } catch (e) {
      setError(errorText(e));
      setBusy(false);
    }
  };

  return (
    <FormLayout>
      {made !== null && made.length === 0 && (
        <FormField size="full">
          <Text size="sm" data-testid="improvement-no-changes">
            {t("improvementRequests.noChanges")}
          </Text>
        </FormField>
      )}
      {made !== null && made.length > 0 && (
        <>
          <FormField size="full">
            <Text size="sm">{t("improvementRequests.whichChanges")}</Text>
          </FormField>
          <FormChecks>
            {made.map((c) => (
              <FormField size="long" key={c.sha}>
                <Checkbox
                  label={
                    <>
                      {subject(c.message)}{" "}
                      <Text span size="xs" c="dimmed">
                        <RelativeTime value={c.committed_at * 1000} />
                      </Text>
                    </>
                  }
                  checked={chosen.includes(c.sha)}
                  onChange={(e) => {
                    const on = e.currentTarget.checked;
                    setChosen((was) => (on ? [...was, c.sha] : was.filter((s) => s !== c.sha)));
                  }}
                  data-testid={`improvement-change-${c.sha}`}
                />
              </FormField>
            ))}
          </FormChecks>
        </>
      )}
      <FormFooter
        onCancel={onClose}
        problem={error}
        action={
          <Button
            data-changes="true"
            onClick={accept}
            loading={busy}
            disabled={made === null}
            data-testid="improvement-accept-confirm"
          >
            {t("improvementRequests.accept")}
          </Button>
        }
      />
    </FormLayout>
  );
}

/** Refers a request to another domain's data stewards, saying why. */
export function ReferImprovement({ id, ...rest }: { id: number | null } & Done) {
  const { t } = useTranslation();
  return (
    <ModalLayout
      opened={id !== null}
      onClose={rest.onClose}
      title={t("improvementRequests.referTitle", { id })}
      data-testid="improvement-refer-modal"
    >
      {id !== null && <ReferForm key={id} id={id} {...rest} />}
    </ModalLayout>
  );
}

function ReferForm({ id, onClose, onDone }: { id: number } & Done) {
  const { t } = useTranslation();
  const { domains } = useDomains();
  const [domain, setDomain] = useState<string | null>(null);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const required = useRequiredFields({ domain, note });

  const refer = async () => {
    if (!required.validate() || domain === null) return;
    setBusy(true);
    setError(null);
    try {
      await referRequest(id, domain, note);
      onDone();
    } catch (e) {
      setError(errorText(e));
      setBusy(false);
    }
  };

  return (
    <FormLayout>
      <FormField size="long">
        <Select
          label={t("improvementRequests.referDomain")}
          data={domains.map((d) => d.id).filter((d) => d !== "")}
          value={domain}
          onChange={setDomain}
          searchable
          data-testid="improvement-refer-domain"
          {...required.field("domain")}
        />
      </FormField>
      <FormField size="full">
        <Textarea
          label={t("improvementRequests.referNote")}
          autosize
          minRows={2}
          value={note}
          onChange={(e) => setNote(e.currentTarget.value)}
          data-testid="improvement-refer-note"
          {...required.field("note")}
        />
      </FormField>
      <FormFooter
        onCancel={onClose}
        problem={error}
        action={
          <Button
            data-changes="true"
            onClick={refer}
            loading={busy}
            data-testid="improvement-refer-confirm"
          >
            {t("improvementRequests.refer")}
          </Button>
        }
      />
    </FormLayout>
  );
}
