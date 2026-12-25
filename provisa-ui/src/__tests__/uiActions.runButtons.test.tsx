// Copyright (c) 2026 Kenneth Stott
// Canary: 7e41b9d6-2c0a-4f83-b5de-90a6c3f1d827
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2114, REQ-2115: a query page's Run may run a write held in its editor, so Polly's press of it
// waits for the person's yes, and a no leaves the statement unrun.

import type { ReactElement } from "react";
import { describe, expect, it, vi } from "vitest";
import { render } from "../test-utils/render";
import { GraphFavorites } from "../components/graph/GraphFavorites";
import { QueryBar } from "../components/graph/QueryBar";
import { SqlEditorPanel } from "../pages/sql/SqlEditorPanel";
import type { SqlTab } from "../pages/sql/types";
import type { Favorite } from "../api/favorites";
import { runUiActions, type UiTarget } from "../mcp/uiActions";

vi.mock("../context/AuthContext", () => ({ useAuth: () => ({ authEnabled: true }) }));

const noop = () => {};
const WRITE = "DELETE FROM sales.orders";

function sqlEditor(on: { run?: () => void; analyze?: () => void }) {
  return (
    <SqlEditorPanel
      tabs={[{ id: "t1", title: "Orders" } as SqlTab]}
      activeTabId="t1"
      switchTab={noop}
      addTab={noop}
      closeTab={noop}
      renameTab={noop}
      nlText=""
      setNlText={noop}
      nlLoading={false}
      setNlLoading={noop}
      nlError=""
      setNlError={noop}
      sqlText={WRITE}
      setSqlText={noop}
      role="analyst"
      sqlExtensions={[]}
      outside={[]}
      outsideError={null}
      editorViewRef={{ current: null }}
      copied={false}
      handleCopy={noop}
      running={false}
      handleRun={on.run ?? noop}
      handleStop={noop}
      handleAnalyze={on.analyze ?? noop}
      analyzeChoices={null}
      chooseAnalyze={noop}
      dismissAnalyzeChoices={noop}
      analyzing={false}
      sampleMode="first"
      setSampleMode={noop}
      sampleSize={100}
      setSampleSize={noop}
      roles={["analyst"]}
      allRoles={null}
      setRole={noop}
      asOf={null}
      setAsOf={noop}
      asRecorded={null}
      setAsRecorded={noop}
      timesOffered={{ asOf: false, asRecorded: false }}
      boundParams={[]}
      viewTable={null}
      viewSaving={false}
      setViewSaving={noop}
      updateTable={async () => ({ success: true, message: "" })}
      onViewSaved={noop}
      canCreateView={false}
      canRequestView={false}
      onOpenViewModal={noop}
    />
  );
}

const queryBar = (language: "cypher" | "sparql") => (run: () => void) => (
  <QueryBar
    onRun={run}
    initialQuery="CREATE (n:Note)"
    onQueryChange={noop}
    autoImpute={false}
    namesOf={() => []}
    onToggleAutoImpute={noop}
    language={language}
  />
);

const favorite = {
  id: 7,
  kind: "query",
  label: "Archive",
  language: "cypher",
  text: "CALL archive_old_orders()",
  available: true,
} as Favorite;

const CASES: [string, (run: () => void) => ReactElement, UiTarget][] = [
  ["the SQL page's Run", (run) => sqlEditor({ run }), { testId: "sql-run" }],
  ["the SQL page's Analyze", (analyze) => sqlEditor({ analyze }), { testId: "sql-analyze" }],
  ["the Graph page's Run", queryBar("cypher"), { role: "button", name: "Run query (Ctrl+Enter)" }],
  ["the SPARQL page's Run", queryBar("sparql"), { role: "button", name: "Run query (Ctrl+Enter)" }],
  [
    "a favorite's Run",
    (run) => <GraphFavorites favorites={[favorite]} error="" onRun={run} />,
    { role: "button", name: "Run" },
  ],
  [
    "GraphiQL's Execute",
    (run) => (
      <button
        type="button"
        className="graphiql-execute-button"
        aria-label="Execute"
        onClick={run}
      />
    ),
    { role: "button", name: "Execute" },
  ],
];

describe("Polly's press of a page's run button", () => {
  it.each(CASES)("asks first on %s, and a no runs nothing", async (_name, page, target) => {
    HTMLElement.prototype.checkVisibility = () => true;
    const run = vi.fn();
    render(page(run));
    const press = [{ do: "press" as const, target }];
    const confirm = vi.fn().mockResolvedValueOnce(false).mockResolvedValueOnce(true);
    const ctx = { confirm, paceMs: 0, waitMs: 300 };

    const declined = await runUiActions(press, ctx);
    expect(confirm).toHaveBeenCalledTimes(1);
    expect(declined.success).toBe(false);
    expect(run).not.toHaveBeenCalled();

    expect((await runUiActions(press, ctx)).success).toBe(true);
    expect(run).toHaveBeenCalledTimes(1);
  });
});
