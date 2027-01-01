// Copyright (c) 2026 Kenneth Stott
// Canary: 2c8f1b8c-cf98-4cd1-b373-375394da05b5
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.
// REQ-1923: a Microsoft 365 source -- whose mail, what is read, and one button. It has two
// shapes: one mailbox, which its owner connects, and the organisation's mailboxes (everyone, a
// group, or a list), read with the organisation's own credential once an administrator has
// allowed it. The person adding a source is asked nothing about how Provisa signs in to
// Microsoft: the client is the organisation's, entered once under Admin › Email.

import { useCallback, useEffect, useState } from "react";
import { Alert, Anchor, Button, Text, TextInput, Textarea } from "@mantine/core";
import { Select } from "../../components/Select";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { serverMessage } from "../../i18n/serverMessage";
import {
  SignInRefused,
  signInSource,
  signInStatus,
  type SignInStatus,
} from "../../lib/sourceSignIn";
import {
  MAIL_PLATFORMS_ROUTE,
  MICROSOFT_365,
  M365_EVERYONE,
  M365_GROUP,
  M365_LIST,
  M365_ONE,
  M365_ORGANISATION,
  m365Mapping,
  m365Resources,
  m365CheckMailboxes,
  m365ConnectMissing,
  m365Mailboxes,
  m365Organisation,
  m365Shapes,
} from "./microsoft365";
import { FieldGroup, FormField } from "../../components/form/FormLayout";
import { MailSinceField } from "./MailSinceField";
import { MailResourcesFields } from "./MailResourcesFields";
import { MAIL } from "./mailResources";

interface Props {
  sourceId: string;
  fields: Record<string, string>;
  setFields: (fields: Record<string, string>) => void;
}

export function Microsoft365Fields({ sourceId, fields, setFields }: Props) {
  const { t } = useTranslation();
  const [status, setStatus] = useState<SignInStatus | null>(null);
  const [problem, setProblem] = useState("");
  const [connecting, setConnecting] = useState(false);
  const [checking, setChecking] = useState(false);
  const [found, setFound] = useState<number | null>(null);
  const organisation = m365Organisation(fields);
  const chosen = m365Mailboxes(fields);
  const refused = useCallback(
    (err: unknown) =>
      serverMessage(
        err instanceof SignInRefused
          ? { code: err.code, params: err.params, detail: err.message }
          : null,
        t("microsoft365Fields.connectFailed"),
      ),
    [t],
  );

  // Whether the organisation has connected Microsoft 365 decides what the form offers.
  useEffect(() => {
    let live = true;
    signInStatus(MICROSOFT_365)
      .then((answered) => live && setStatus(answered))
      .catch((err: unknown) => live && setProblem(refused(err)));
    return () => {
      live = false;
    };
  }, [refused]);

  // A new source opens on a shape the organisation's entry can do. A stored source states its
  // shape (m365FieldsFromMapping) and keeps it, with everything else it holds.
  useEffect(() => {
    if (status === null || fields.m365_whose) return;
    setFields({ ...fields, m365_whose: m365Shapes(status, "").opensOn });
    // eslint-disable-next-line react-hooks/exhaustive-deps -- decided once, when the entry is known
  }, [status]);

  // Whether this mailbox's owner has signed in is the server's to say: it keeps the approval.
  const account = (fields.m365_account ?? "").trim();
  useEffect(() => {
    if (!sourceId.trim() || !account) return;
    let live = true;
    signInStatus(MICROSOFT_365, { source_id: sourceId, account })
      .then((answered) => {
        if (!live || !answered.connected) return;
        setFields({
          ...fields,
          m365_connected_as: account,
          m365_connected_at: answered.connected_at ?? "",
        });
      })
      .catch(() => undefined); // the organisation's status above already says what is wrong
    return () => {
      live = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- asked when the mailbox named changes
  }, [sourceId, account]);

  const connect = async () => {
    setProblem("");
    setConnecting(true);
    try {
      const done = await signInSource({
        source_id: sourceId.trim(),
        kind: MICROSOFT_365,
        account: fields.m365_account.trim(),
        // REQ-1994: the server asks Microsoft for the scopes of what this mapping reads.
        mapping: m365Mapping(fields),
      });
      setFields({
        ...fields,
        m365_connected_as: done.account,
        m365_connected_at: new Date().toISOString(),
        m365_earlier_approval: "", // superseded by the approval just given
      });
    } catch (err) {
      setProblem(refused(err));
    } finally {
      setConnecting(false);
    }
  };

  // Another choice of mailboxes is not the one that was counted.
  const choose = (changed: Record<string, string>) => {
    setFound(null);
    setFields({ ...fields, ...changed });
  };

  const check = async () => {
    if (chosen === null) return;
    setProblem("");
    setFound(null);
    setChecking(true);
    try {
      setFound(await m365CheckMailboxes(chosen));
    } catch (err) {
      setProblem(refused(err));
    } finally {
      setChecking(false);
    }
  };

  // What the form offers follows what the organisation's entry can do.
  const shapes = m365Shapes(status, fields.m365_whose ?? "");
  const notSetUp = status !== null && !status.configured;
  const notAllowed =
    organisation && status !== null && status.configured && !status.organisation_mailboxes;
  // Where an administrator sets it up, named as the menu names it in this language.
  const where = `${t("navBar.groupAdmin")} › ${t("navBar.itemEmail")}`;
  return (
    <>
      <FormField
        docs="sources/#google-workspace-and-microsoft-365"
        help={t("microsoft365Fields.whoseHelp")}
        size="medium"
      >
        <Select
          label={t("microsoft365Fields.whose")}
          data={[
            { value: M365_ONE, label: t("microsoft365Fields.whoseOne") },
            { value: M365_ORGANISATION, label: t("microsoft365Fields.whoseOrganisation") },
          ].filter((choice) => shapes.offered.includes(choice.value))}
          value={organisation ? M365_ORGANISATION : M365_ONE}
          onChange={(value) => choose({ m365_whose: value ?? M365_ONE })}
          allowDeselect={false}
          data-testid="microsoft-365-m365_whose"
        />
      </FormField>
      {!organisation && (
        <>
          {/* The button that connects the mailbox sits at the end of its address. */}
          <FieldGroup>
            <FormField
              section="authentication"
              hint={t("microsoft365Fields.accountHelp")}
              size="medium"
            >
              <TextInput
                label={t("microsoft365Fields.account")}
                placeholder="ada@example.com"
                required
                value={fields.m365_account ?? ""}
                // Another mailbox is not the one that was approved: the approval is asked again.
                onChange={(e) =>
                  setFields({
                    ...fields,
                    m365_account: e.currentTarget.value,
                    m365_earlier_approval: "",
                    m365_connected_as: "",
                    m365_connected_at: "",
                  })
                }
                data-testid="microsoft-365-m365_account"
              />
            </FormField>
            {!notSetUp && (
              <Button
                data-changes="true"
                type="button"
                onClick={connect}
                loading={connecting}
                disabled={status === null || m365ConnectMissing(fields, sourceId).length > 0}
                data-testid="microsoft-365-connect"
              >
                {t("microsoft365Fields.connect")}
              </Button>
            )}
          </FieldGroup>
        </>
      )}
      {organisation && (
        <>
          {/* The button that checks the choice sits at its end. */}
          <FieldGroup>
            <FormField size="medium">
              <Select
                label={t("microsoft365Fields.choice")}
                data={[
                  { value: M365_EVERYONE, label: t("microsoft365Fields.choiceEveryone") },
                  { value: M365_GROUP, label: t("microsoft365Fields.choiceGroup") },
                  { value: M365_LIST, label: t("microsoft365Fields.choiceList") },
                ]}
                value={fields.m365_choice ?? null}
                onChange={(value) => choose({ m365_choice: value ?? "" })}
                required
                allowDeselect={false}
                data-testid="microsoft-365-m365_choice"
              />
            </FormField>
            {!notSetUp && !notAllowed && (
              <Button
                type="button"
                variant="default"
                onClick={check}
                loading={checking}
                disabled={status === null || chosen === null}
                data-testid="microsoft-365-check"
              >
                {t("microsoft365Fields.check")}
              </Button>
            )}
          </FieldGroup>
          {fields.m365_choice === M365_GROUP && (
            <FormField
              docs="sources/#google-workspace-and-microsoft-365"
              help={t("microsoft365Fields.groupHelp")}
              size="medium"
            >
              <TextInput
                label={t("microsoft365Fields.group")}
                placeholder="sales@example.com"
                required
                value={fields.m365_group ?? ""}
                onChange={(e) => choose({ m365_group: e.currentTarget.value })}
                data-testid="microsoft-365-m365_group"
              />
            </FormField>
          )}
          {fields.m365_choice === M365_LIST && (
            <FormField hint={t("microsoft365Fields.listHelp")} size="full">
              <Textarea
                label={t("microsoft365Fields.list")}
                placeholder={"ada@example.com\ngrace@example.com"}
                autosize
                minRows={3}
                required
                value={fields.m365_list ?? ""}
                onChange={(e) => choose({ m365_list: e.currentTarget.value })}
                data-testid="microsoft-365-m365_list"
              />
            </FormField>
          )}
          <FormField size="full">
            <Text size="sm" c="dimmed" data-testid="microsoft-365-every-mailbox">
              {t("microsoft365Fields.everyMailbox")}
            </Text>
          </FormField>
        </>
      )}
      <MailResourcesFields
        prefix="m365"
        testPrefix="microsoft-365"
        fields={fields}
        // What the source reads is what was approved: another choice asks the approval again.
        setAsked={(changed) =>
          setFields({
            ...fields,
            ...changed,
            m365_earlier_approval: "",
            m365_connected_as: "",
            m365_connected_at: "",
          })
        }
        set={(changed) => setFields({ ...fields, ...changed })}
        checkDays
      />
      {/* Whichever mailboxes are read: nothing received before this date is held. */}
      {m365Resources(fields).includes(MAIL) && (
        <MailSinceField
          value={fields.m365_mail_since ?? ""}
          onChange={(value) => setFields({ ...fields, m365_mail_since: value })}
          testId="microsoft-365-m365_mail_since"
        />
      )}
      {notSetUp && (
        <FormField size="full">
          <Alert color="yellow" variant="light" data-testid="microsoft-365-not-set-up">
            {status.may_configure ? (
              <>
                {t("microsoft365Fields.notSetUp")}{" "}
                <Anchor
                  component={Link}
                  to={MAIL_PLATFORMS_ROUTE}
                  data-testid="microsoft-365-set-up"
                >
                  {t("microsoft365Fields.setUpLink", { where })}
                </Anchor>
              </>
            ) : (
              t("microsoft365Fields.notSetUpAsk", { where })
            )}
          </Alert>
        </FormField>
      )}
      {notAllowed && (
        <FormField size="full">
          <Alert color="yellow" variant="light" data-testid="microsoft-365-not-allowed">
            {status.may_configure ? (
              <>
                {t("microsoft365Fields.notAllowed")}{" "}
                <Anchor
                  component={Link}
                  to={MAIL_PLATFORMS_ROUTE}
                  data-testid="microsoft-365-allow"
                >
                  {t("microsoft365Fields.allowLink", { where })}
                </Anchor>
              </>
            ) : (
              t("microsoft365Fields.notAllowedAsk", { where })
            )}
          </Alert>
        </FormField>
      )}
      {organisation && !notSetUp && !notAllowed && found !== null && (
        <FormField size="full">
          <Alert color="green" variant="light" py={4} px="sm" data-testid="microsoft-365-found">
            {t("microsoft365Fields.found", { count: found })}
          </Alert>
        </FormField>
      )}
      {!organisation && !notSetUp && fields.m365_connected_as && (
        <FormField size="full">
          <Alert color="green" variant="light" py={4} px="sm" data-testid="microsoft-365-connected">
            {fields.m365_connected_at
              ? t("microsoft365Fields.connectedOn", {
                  account: fields.m365_connected_as,
                  date: new Date(fields.m365_connected_at).toLocaleDateString(),
                })
              : t("microsoft365Fields.connected", { account: fields.m365_connected_as })}
          </Alert>
        </FormField>
      )}
      {problem && (
        <FormField size="full">
          <Alert color="red" variant="light" data-testid="microsoft-365-problem">
            {problem}
          </Alert>
        </FormField>
      )}
    </>
  );
}
