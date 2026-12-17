// Copyright (c) 2026 Kenneth Stott
// Canary: 7c2e9a14-3b5d-4f60-a8e1-9d4b0c6f2a83
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Alert, Checkbox, NumberInput, Stack, Text } from "@mantine/core";
import { notifySuccess } from "../../lib/notifySuccess";
import { fetchApprovalHook, setApprovalHook, type ApprovalHookState } from "../../api/approvalHook";
import { FormChecks, FormField, FormFooter, FormLayout } from "../form/FormLayout";

// REQ-203: remembering the approval service's answers for a short time. Off by default; on, a
// change at the service takes up to that time to hold and the service no longer sees every query.
export function ApprovalHookTab() {
  const { t } = useTranslation();
  const [s, setS] = useState<ApprovalHookState | null>(null);
  const [on, setOn] = useState(false);
  // What the seconds box holds: a number, or "" while it is empty.
  const [seconds, setSeconds] = useState<number | string>(0);
  const [saving, setSaving] = useState(false);
  const [restartMsg, setRestartMsg] = useState("");
  const [error, setError] = useState("");

  const load = () =>
    fetchApprovalHook()
      .then((h) => {
        setS(h);
        setOn(h.remember_s > 0);
        setSeconds(h.remember_s);
      })
      .catch((e) => setError(String(e)));

  useEffect(() => {
    load();
  }, []);

  // Called from the form, which is shown only once the hook's state is loaded.
  const save = async (hook: ApprovalHookState) => {
    setRestartMsg("");
    setError("");
    // An empty or out-of-range box is refused here, saying so: it never turns remembering off.
    if (on && (typeof seconds !== "number" || seconds < 1 || seconds > hook.remember_max_s)) {
      setError(t("approvalHookTab.secondsRequired", { max: hook.remember_max_s }));
      return;
    }
    setSaving(true);
    try {
      const res = await setApprovalHook({ remember_s: on ? (seconds as number) : 0 });
      // REQ-2386: a save that needs a restart stays inline as a warning; a plain save is a toast.
      if (res.restart_required) setRestartMsg(t("approvalHookTab.savedRestartRequired"));
      else notifySuccess(t("approvalHookTab.saved"));
      load();
    } catch (e) {
      setError(String(e));
    } finally {
      setSaving(false);
    }
  };

  if (error && !s) return <Alert color="red">{error}</Alert>;
  if (!s) return <Text>{t("approvalHookTab.loading")}</Text>;
  if (!s.configured)
    return (
      <Text c="dimmed" data-testid="approval-hook-not-configured">
        {t("approvalHookTab.notConfigured")}
      </Text>
    );

  return (
    <Stack gap="md">
      <Text c="dimmed">{t("approvalHookTab.intro")}</Text>

      <FormLayout>
        <FormChecks>
          <FormField size="medium">
            <Checkbox
              label={t("approvalHookTab.rememberLabel")}
              checked={on}
              onChange={(e) => {
                const checked = e.currentTarget.checked;
                setOn(checked);
                if (checked) setSeconds(s.remember_on_s);
              }}
              data-testid="approval-hook-remember"
            />
          </FormField>
        </FormChecks>
        {on && (
          <FormField size="short">
            <NumberInput
              label={t("approvalHookTab.secondsLabel")}
              value={seconds}
              min={1}
              max={s.remember_max_s}
              step={1}
              allowNegative={false}
              onChange={setSeconds}
              data-testid="approval-hook-remember-seconds"
            />
          </FormField>
        )}
      </FormLayout>

      <Alert color="yellow" variant="light" data-testid="approval-hook-remember-warning">
        {t("approvalHookTab.rememberWarning", {
          seconds: on && typeof seconds === "number" ? seconds : s.remember_on_s,
        })}
      </Alert>

      <FormFooter
        onSave={() => save(s)}
        saving={saving}
        saveProps={{ "data-testid": "approval-hook-save-button" }}
      >
        {restartMsg && (
          <Text c="orange" size="sm">
            {restartMsg}
          </Text>
        )}
        {error && (
          <Text c="red" size="sm">
            {error}
          </Text>
        )}
      </FormFooter>
    </Stack>
  );
}
