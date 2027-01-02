// Copyright (c) 2026 Kenneth Stott
// Canary: c69c8463-a919-4d3d-9deb-355db06d6e31
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import type { ReactElement, ReactNode } from "react";
import { render, type RenderOptions } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { I18nextProvider } from "react-i18next";
import { BrowserRouter, MemoryRouter, type MemoryRouterProps } from "react-router-dom";
import { MockedProvider } from "@apollo/client/testing/react";
import type { MockedResponse } from "@apollo/client/testing";
import { theme } from "../theme/theme";
import i18n from "../i18n";
import { PollyProvider } from "../context/PollyContext";
import { FormLayout } from "../components/form/FormLayout";
import {
  CopiedTags,
  MaterializeViewBecomesRequest,
  SuggestColumnAliases,
  TextProposal,
} from "../hooks/admin.graphql";
import { toSnakeCase } from "../naming";

// REQ-2361: the admin's column alias suggestion (naming.suggest_column_alias: a column's snake-case
// name, or null where it is already so named), answered here as the server answers it so every
// form that previews columns gets its suggestions. namingVectors.test.ts pins toSnakeCase to the
// server's rule. A test asserting on a suggestion passes its own mock first.
const COLUMN_ALIAS_SUGGESTIONS: MockedResponse<
  { suggestColumnAliases: (string | null)[] },
  { columns: string[] }
> = {
  request: { query: SuggestColumnAliases, variables: () => true },
  maxUsageCount: Number.POSITIVE_INFINITY,
  result: ({ columns }) => ({
    data: {
      suggestColumnAliases: columns.map((c) => {
        const snake = toSnakeCase(c);
        return snake !== c ? snake : null;
      }),
    },
  }),
};

// REQ-2282: what registering a table proposes for its text, answered as for an application source,
// whose tables are never sampled. A test of the proposal passes its own mock first.
const NO_TEXT_PROPOSAL: MockedResponse = {
  request: { query: TextProposal, variables: () => true },
  maxUsageCount: Number.POSITIVE_INFINITY,
  result: {
    data: {
      textProposal: {
        status: "source_declares",
        error: null,
        columns: [],
        key: [],
        suggestedKey: null,
        updatesFollowed: false,
        suggestedTimestamp: null,
      },
    },
  },
};

// REQ-2516: whether a materialized view's save would become a request, answered as for a holder of
// the right. A test of the notice passes its own mock first.
const MATERIALIZE_ALLOWED: MockedResponse = {
  request: { query: MaterializeViewBecomesRequest, variables: () => true },
  maxUsageCount: Number.POSITIVE_INFINITY,
  result: { data: { materializeViewBecomesRequest: false } },
};

// REQ-1375: the tags a save would copy to the columns it derives, answered as none. A test of them
// passes its own mock first.
const NO_COPIED_TAGS: MockedResponse = {
  request: { query: CopiedTags, variables: () => true },
  maxUsageCount: Number.POSITIVE_INFINITY,
  result: { data: { copiedTags: [] } },
};

// Wraps components in the same MantineProvider + i18n runtime the app uses so
// component tests exercise real theming and translated strings (REQ-1016). The
// MockedProvider satisfies Apollo hooks (e.g. the REQ-1143 refresh-policy
// preview) that need a client in context; unmocked operations simply never
// resolve. Callers that assert on a hook's data pass `mocks` so the real hook
// resolves through Apollo rather than needing a leak-prone module mock.
// MemoryRouter satisfies REQ-1387's useSearchParams deep-linking. `initialEntries` lets a
// caller seed the route/query-string a test depends on instead of nesting its own Router.
// `browserRouter` renders under the app's own BrowserRouter instead, for a test of the address bar
// (`window.location`), which the test sets and clears itself.
function makeWrapper(
  mocks: readonly MockedResponse[],
  initialEntries?: MemoryRouterProps["initialEntries"],
  inForm = false,
  browserRouter = false,
) {
  return function AllProviders({ children }: { children: ReactNode }) {
    const page = (
      <PollyProvider>{inForm ? <FormLayout>{children}</FormLayout> : children}</PollyProvider>
    );
    return (
      <MockedProvider
        mocks={[
          ...mocks,
          COLUMN_ALIAS_SUGGESTIONS,
          NO_TEXT_PROPOSAL,
          MATERIALIZE_ALLOWED,
          NO_COPIED_TAGS,
        ]}
      >
        <MantineProvider theme={theme} defaultColorScheme="dark">
          <I18nextProvider i18n={i18n}>
            {browserRouter ? (
              <BrowserRouter>{page}</BrowserRouter>
            ) : (
              <MemoryRouter initialEntries={initialEntries}>{page}</MemoryRouter>
            )}
          </I18nextProvider>
        </MantineProvider>
      </MockedProvider>
    );
  };
}

export function renderWithProviders(
  ui: ReactElement,
  options?: Omit<RenderOptions, "wrapper"> & {
    mocks?: readonly MockedResponse[];
    initialEntries?: MemoryRouterProps["initialEntries"];
    browserRouter?: boolean;
  },
) {
  const { mocks = [], initialEntries, browserRouter, ...renderOptions } = options ?? {};
  return render(ui, {
    wrapper: makeWrapper(mocks, initialEntries, false, browserRouter),
    ...renderOptions,
  });
}

/**
 * Renders a section of a form on its own. A form's fields live in the shared form layout
 * (REQ-1968) and refuse to render outside one, so a section tested alone is given one.
 */
export function renderInForm(
  ui: ReactElement,
  options?: Omit<RenderOptions, "wrapper"> & {
    mocks?: readonly MockedResponse[];
    initialEntries?: MemoryRouterProps["initialEntries"];
  },
) {
  const { mocks = [], initialEntries, ...renderOptions } = options ?? {};
  return render(ui, { wrapper: makeWrapper(mocks, initialEntries, true), ...renderOptions });
}

export * from "@testing-library/react";
export { renderWithProviders as render };
