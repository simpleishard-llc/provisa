// Copyright (c) 2026 Kenneth Stott
// Canary: 9c4a7f20-1e58-4b39-a6d2-3f80b5e1c947
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2425: My pins, opened from the user menu (`?pins=open`, on any page). The person's pins (the
// signed-in person's, or with sign-in off the dev's, amended 2026-12-21), read from the server,
// grouped by kind. Opening a query returns to its surface with the
// query loaded; opening a view, metric or report opens its page. A pin grants nothing: one the
// person can no longer open is shown as unavailable. Pins are renamed and removed here.

import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { useNavigate } from "react-router-dom";
import { ActionIcon, Badge, Button, Group, Stack, Text, TextInput } from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { Pencil, Trash2 } from "lucide-react";
import { deletePin, fetchPins, renamePin, type Pin, type PinKind } from "../api/pins";
import { ModalLayout } from "./modal/ModalLayout";
import { FormField, FormFooter, FormLayout } from "./form/FormLayout";
import { useRequiredFields } from "./form/useRequiredFields";
import { EmptyState } from "./list/EmptyState";
import { detailHref } from "./list/useDetailParam";
import { Tip } from "./Tip";

/** The kinds, in the order their groups are shown. */
const KINDS: readonly PinKind[] = ["query", "view", "metric", "report"];

/** Where a pinned query opens, by its language, with the query loaded. Each authoring surface
 *  that pins a query is added here with its PinButton. */
const QUERY_SURFACES: Partial<Record<string, string>> = { sql: "/sql" };

/** Whether `pin` can be opened here: it is available and its surface takes it. */
function opensHere(pin: Pin): boolean {
  if (!pin.available) return false;
  return pin.kind !== "query" || QUERY_SURFACES[pin.language ?? ""] !== undefined;
}

function RenameDialog({
  pin,
  onClose,
  onRenamed,
}: {
  pin: Pin;
  onClose: () => void;
  onRenamed: (pin: Pin) => void;
}) {
  const { t } = useTranslation();
  const [label, setLabel] = useState(pin.label);
  // REQ-1968: an empty label never disables Save; Save marks the field and refuses.
  const required = useRequiredFields({ label: label.trim() });
  const save = async () => {
    if (!required.validate()) return;
    try {
      onRenamed(await renamePin(pin.id, label.trim()));
    } catch (e) {
      notifications.show({ color: "red", message: e instanceof Error ? e.message : String(e) });
    }
  };
  return (
    <ModalLayout opened onClose={onClose} title={t("pins.renameTitle")} size="sm">
      <FormLayout>
        <FormField size="medium">
          <TextInput
            {...required.field("label")}
            label={t("pins.label")}
            value={label}
            onChange={(e) => setLabel(e.currentTarget.value)}
            data-autofocus
            data-testid="pin-rename-input"
          />
        </FormField>
        <FormFooter
          onSave={save}
          onCancel={onClose}
          saveProps={{ "data-testid": "pin-rename-save" }}
        />
      </FormLayout>
    </ModalLayout>
  );
}

export function MyPinsModal({ onClose }: { onClose: () => void }) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const [pins, setPins] = useState<Pin[] | null>(null);
  const [error, setError] = useState("");
  const [renaming, setRenaming] = useState<Pin | null>(null);

  useEffect(() => {
    let live = true;
    fetchPins().then(
      (read) => {
        if (live) setPins(read.pins);
      },
      (e: unknown) => {
        if (live) setError(e instanceof Error ? e.message : String(e));
      },
    );
    return () => {
      live = false;
    };
  }, []);

  const open = (pin: Pin) => {
    // Each address names a page without `pins`, so the dialog closes as the page opens.
    if (pin.kind === "query") {
      navigate(QUERY_SURFACES[pin.language ?? ""] as string, { state: { sql: pin.text } });
    } else if (pin.kind === "view") {
      navigate(detailHref("views", pin.objectId as string));
    } else if (pin.kind === "metric") {
      navigate(detailHref("metrics", pin.objectId as string));
    } else {
      navigate(detailHref("reports", pin.target as string));
    }
  };

  const remove = async (pin: Pin) => {
    try {
      await deletePin(pin.id);
      setPins((held) => (held ?? []).filter((p) => p.id !== pin.id));
    } catch (e) {
      notifications.show({ color: "red", message: e instanceof Error ? e.message : String(e) });
    }
  };

  const groups = KINDS.map((kind) => ({
    kind,
    pins: (pins ?? []).filter((p) => p.kind === kind),
  })).filter((g) => g.pins.length > 0);

  return (
    <>
      <ModalLayout opened onClose={onClose} title={t("pins.title")} size="lg">
        <Stack gap="md" data-testid="my-pins">
          {error && (
            <Text size="sm" c="red" role="alert">
              {error}
            </Text>
          )}
          {pins !== null && pins.length === 0 && (
            // REQ-2277 rule 16: queries are pinned in SQL Explorer, the one surface listed in
            // QUERY_SURFACES, so the empty state's button opens it.
            <EmptyState
              testId="my-pins-empty"
              message={t("pins.empty")}
              action={{ label: t("sqlPage.title"), onClick: () => navigate("/sql") }}
            />
          )}
          {groups.map((group) => (
            <Stack gap={4} key={group.kind} data-testid={`my-pins-group-${group.kind}`}>
              <Text size="xs" fw={600} c="dimmed" tt="uppercase">
                {t(`pins.kind.${group.kind}`)}
              </Text>
              {group.pins.map((pin) => (
                <Group
                  key={pin.id}
                  gap="xs"
                  wrap="nowrap"
                  justify="space-between"
                  data-testid={`my-pin-${pin.id}`}
                >
                  <Group gap="xs" wrap="nowrap" style={{ minWidth: 0 }}>
                    {opensHere(pin) ? (
                      <Button
                        variant="subtle"
                        size="compact-sm"
                        onClick={() => open(pin)}
                        data-testid={`my-pin-open-${pin.id}`}
                      >
                        {pin.label}
                      </Button>
                    ) : (
                      <Text size="sm" c="dimmed" truncate>
                        {pin.label}
                      </Text>
                    )}
                    {pin.language && (
                      <Badge size="xs" variant="light" style={{ textTransform: "none" }}>
                        {pin.language.toUpperCase()}
                      </Badge>
                    )}
                    {!pin.available && (
                      <Tip text={t("pins.unavailableHint")}>
                        <Badge
                          size="xs"
                          color="gray"
                          variant="outline"
                          data-testid={`my-pin-unavailable-${pin.id}`}
                        >
                          {t("pins.unavailable")}
                        </Badge>
                      </Tip>
                    )}
                  </Group>
                  <Group gap={2} wrap="nowrap">
                    <Tip text={t("pins.rename")} named>
                      <ActionIcon
                        variant="subtle"
                        size="sm"
                        aria-label={t("pins.rename")}
                        onClick={() => setRenaming(pin)}
                        data-testid={`my-pin-rename-${pin.id}`}
                      >
                        <Pencil size={14} aria-hidden />
                      </ActionIcon>
                    </Tip>
                    <Tip text={t("pins.remove")} named>
                      <ActionIcon
                        variant="subtle"
                        size="sm"
                        color="red"
                        aria-label={t("pins.remove")}
                        onClick={() => void remove(pin)}
                        data-testid={`my-pin-remove-${pin.id}`}
                      >
                        <Trash2 size={14} aria-hidden />
                      </ActionIcon>
                    </Tip>
                  </Group>
                </Group>
              ))}
            </Stack>
          ))}
        </Stack>
      </ModalLayout>
      {renaming !== null && (
        <RenameDialog
          pin={renaming}
          onClose={() => setRenaming(null)}
          onRenamed={(renamed) => {
            setPins((held) => (held ?? []).map((p) => (p.id === renamed.id ? renamed : p)));
            setRenaming(null);
          }}
        />
      )}
    </>
  );
}
