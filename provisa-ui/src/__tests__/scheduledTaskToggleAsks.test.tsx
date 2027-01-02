// Copyright (c) 2026 Kenneth Stott
// Canary: e8c7cd1d-d961-4c19-a8a0-a36caae0be37
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2471 review 3 (R1-bis): Polly's steps pressed an agent trigger's enable button with no yes
// from the person, since the button carried no data-changes. It changes something: she asks, and a
// no leaves the trigger as it is.

import { expect, it, vi } from "vitest";
import { render, screen, fireEvent } from "../test-utils/render";
import { runUiActions } from "../mcp/uiActions";
import { ScheduledTasks } from "../components/admin/ScheduledTasks";

const toggleSpy = vi.fn(async () => ({ success: true, message: "ok" }));
const tasks = [
  {
    id: "stock",
    name: "Stock desk",
    firesOn: "schedule",
    cronExpression: "*/5 * * * *",
    everyMinutes: null,
    onTable: null,
    onEvent: null,
    webhookUrl: null,
    kind: "agent",
    sql: null,
    command: null,
    agent: "stock_desk",
    person: "alice",
    role: null,
    enabled: false,
    lastRunAt: null,
    lastOutcome: null,
    lastError: null,
    lastFiredBy: null,
    nextRunAt: null,
  },
];
vi.mock("../hooks/useAdminOpsQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../hooks/useAdminOpsQueries")>()),
  useScheduledTasks: () => ({ scheduledTasks: tasks, loading: false, refetch: vi.fn() }),
  useToggleScheduledTask: () => ({ toggleScheduledTask: toggleSpy }),
  useCreateScheduledTask: () => ({ createScheduledTask: vi.fn() }),
  useUpdateScheduledTask: () => ({ updateScheduledTask: vi.fn() }),
  useDeleteScheduledTask: () => ({ deleteScheduledTask: vi.fn() }),
  useTriggerLoad: () => ({ load: null, loading: false, error: undefined }),
}));
vi.mock("../hooks/useTextEmbeddings", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../hooks/useTextEmbeddings")>()),
  useTextEmbeddings: () => ({ embeddings: [], loading: false, error: undefined }),
  useManageTextEmbedding: () => ({ runNow: vi.fn(), setPaused: vi.fn() }),
}));
vi.mock("../hooks/useAdminQueries", () => ({
  useRoles: () => ({ roles: [], loading: false }),
  useTables: () => ({ tables: [], loading: false }),
}));
vi.mock("../api/actions", () => ({
  fetchActions: vi.fn(async () => ({ functions: [], webhooks: [] })),
}));
vi.mock("../api/agents", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/agents")>()),
  fetchAgents: vi.fn(async () => [{ name: "stock_desk" }]),
}));

it("asks before Polly's steps turn an agent trigger on, and a no leaves it off", async () => {
  localStorage.clear();
  render(<ScheduledTasks title="Triggers" />);
  fireEvent.click(await screen.findByTestId("scheduled-task-row-stock"));
  await screen.findByTestId("scheduled-task-toggle");
  const confirm = vi.fn(async () => false);
  const done = await runUiActions([{ do: "press", target: { testId: "scheduled-task-toggle" } }], {
    confirm,
    paceMs: 0,
    waitMs: 2000,
  });
  expect(done.success).toBe(false);
  expect(confirm).toHaveBeenCalledTimes(1);
  expect(toggleSpy).not.toHaveBeenCalled();
});
