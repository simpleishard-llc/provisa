// Copyright (c) 2026 Kenneth Stott
// Canary: 7651032b-2635-48a2-a200-411a45348402
//
// This source code is licensed under the Business Source License 1.1

// REQ-2451: a Logs source is saved although one of its logs could not be read, since one log never
// holds back another; the save's answer says which log and why, and it stays until it is closed.

import { notifications } from "@mantine/notifications";
import { serverMessage, type ServerMessageShape } from "../../i18n/serverMessage";

export function showLogNotes(saved: ServerMessageShape): void {
  if (saved.code !== "schema.logs_saved_with_notes") return;
  notifications.show({
    color: "yellow",
    message: serverMessage(saved, saved.message ?? ""),
    autoClose: false,
  });
}
