// Copyright (c) 2026 Kenneth Stott
// Canary: 63a717d3-3355-4c17-9af1-d9b540f6ffa4
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2367: the lists that are not sorted tables page through the same shared paging: the
// repository's commits and files, a contract panel's preview rows and a modeling wizard's tables.
// Each holds 10,000 items and draws one page of them.

import { describe, it, expect, vi } from "vitest";
import { fireEvent, render, screen } from "../test-utils/render";
import type { ModelPlan, PlannedEntity } from "../pages/tables/modeling/plan";

const COUNT = 10_000;
const pad = (i: number) => String(i).padStart(5, "0");

vi.mock("../api/environments", () => ({
  fetchRepoBranches: vi.fn(async () => ["prod"]),
  fetchRepoHistory: vi.fn(async () =>
    Array.from({ length: COUNT }, (_, i) => ({
      sha: `${pad(i)}aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa`,
      author: "sam",
      message: `commit ${i}`,
      committed_at: i,
      requests: [],
    })),
  ),
  fetchRepoFiles: vi.fn(async () =>
    Array.from({ length: COUNT }, (_, i) => `domains/d_${pad(i)}.yaml`),
  ),
  fetchRepoFile: vi.fn(async () => ""),
}));

vi.mock("../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../hooks/useAdminQueries")>()),
  useRegisterEntity: () => ({ registerEntity: vi.fn() }),
  useRegisterFact: () => ({ registerFact: vi.fn() }),
  useCreateRelationships: () => ({ createRelationships: vi.fn() }),
  useTables: () => ({ tables: [], loading: false, refetch: vi.fn() }),
}));

import { RepoBrowser } from "../components/admin/RepoBrowser";
import { ContractPanel } from "../pages/data-products/ContractLayout";
import { ModelReview } from "../pages/tables/modeling/ModelReview";

describe("REQ-2367 the repository browser with 10,000 commits and 10,000 files", () => {
  it("draws one page of each, and turns to a later page", async () => {
    render(<RepoBrowser orgId="acme" />);
    await screen.findByTestId("repo-paths-pager");
    await screen.findByTestId("repo-commits-pager");
    expect(document.querySelectorAll('[data-testid^="repo-path-"]').length).toBe(50);
    expect(document.querySelectorAll('[data-testid^="repo-commit-"]').length).toBe(50);
    expect(screen.queryByTestId("repo-path-domains/d_00050.yaml")).toBeNull();
    fireEvent.click(
      screen.getByTestId("repo-paths-pager").querySelector('button[aria-current="page"] + button')!,
    );
    expect(screen.getByTestId("repo-path-domains/d_00050.yaml")).toBeInTheDocument();
    expect(document.querySelectorAll('[data-testid^="repo-path-"]').length).toBe(50);
  });
});

describe("REQ-2367 a contract panel previewing 10,000 rows", () => {
  it("draws one page of them", () => {
    render(
      <ContractPanel
        section="schema"
        label="Schema"
        testId="contract-schema"
        tables={[
          {
            name: "properties",
            rows: Array.from({ length: COUNT }, (_, i) => ({ name: `col_${pad(i)}` })),
            columns: [{ name: "name" }],
          },
        ]}
      />,
    );
    expect(screen.getByTestId("contract-properties-pager")).toBeInTheDocument();
    expect(document.querySelectorAll("tbody tr.list-row").length).toBe(50);
  });
});

const entity = (i: number): PlannedEntity => ({
  id: `t${i}`,
  role: "hub",
  name: `hub_${pad(i)}`,
  source: "orders",
  describe: () => `hub number ${i}`,
  primitive: "entity",
  key: ["id"],
  attributes: [],
  history: "none",
  validTime: null,
  recordedTime: null,
  relationships: [],
});

describe("REQ-2367 a modeling wizard's review of 10,000 tables", () => {
  it("draws one page of them", () => {
    const plan: ModelPlan = {
      domainId: "sales",
      tables: Array.from({ length: COUNT }, (_, i) => entity(i)),
      notCreated: [],
    };
    render(
      <ModelReview
        plan={plan}
        index={0}
        progress={0}
        steps={[{ key: "review", label: "Review" }]}
        onStep={vi.fn()}
        onBack={vi.fn()}
        onClose={vi.fn()}
        onDone={vi.fn()}
        onCreated={vi.fn()}
      />,
    );
    expect(screen.getByTestId("wizard-review-pager")).toBeInTheDocument();
    expect(document.querySelectorAll('[data-testid^="wizard-review-name-"]').length).toBe(50);
    expect(screen.queryByTestId(`wizard-review-t${COUNT - 1}`)).toBeNull();
  });
});
