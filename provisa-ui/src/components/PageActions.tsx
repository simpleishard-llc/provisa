// Copyright (c) 2026 Kenneth Stott
// Canary: e570de1b-4398-4d17-8da7-1439a1dc60d3
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A page header's command buttons (div.page-header: title, filter, actions). When the header is too
// narrow for every button, the buttons move from the end, in order, into a (...) menu (the shared
// OverflowRow), so the row never crowds or clips. The filter gives first: the header's grid lets its track shrink to its
// minimum (App.css, --page-filter-min) before the actions track is short of room. The page's one
// (?) help is its title's (PageTitle), so nothing that must stay visible stands in this row.
// Each button is a PageCommand: its description and documentation open on hover in the row, and
// stand beneath it in the menu (maintainer 2026-11-28).

import { Children, cloneElement, isValidElement, type ReactElement, type ReactNode } from "react";
import { CapabilityGate } from "./CapabilityGate";
import { OverflowRow } from "./OverflowRow";
import { PageCommand, type PageCommandProps } from "./PageCommand";

/** A command the row holds: a PageCommand, or a CapabilityGate around one (a command only some
 * roles have; the gate draws nothing, or the command inert and badged, for the others). */
type Command =
  ReactElement<PageCommandProps> | ReactElement<{ children: ReactElement<PageCommandProps> }>;

const isCommand = (node: unknown): node is ReactElement<PageCommandProps> =>
  isValidElement(node) && node.type === PageCommand;

/** The row's commands. Anything else is a page built wrong: toolbarGuard fails it statically, and
 * this throws for one that reaches the browser, rather than draw a command with no help. */
function commandsOf(children: ReactNode): Command[] {
  return Children.toArray(children)
    .filter(isValidElement)
    .map((item) => {
      if (isCommand(item)) return item;
      const inner = (item.props as { children?: unknown }).children;
      if (item.type === CapabilityGate && isCommand(inner))
        return item as ReactElement<{ children: ReactElement<PageCommandProps> }>;
      throw new Error("PageActions holds only PageCommand children (description and docs)");
    });
}

/** The command as the (...) menu draws it: its description and link stand beneath it. */
function inMenu(item: Command): ReactElement {
  if (isCommand(item)) return cloneElement(item, { inMenu: true });
  const gated = item as ReactElement<{ children: ReactElement<PageCommandProps> }>;
  return cloneElement(gated, {}, cloneElement(gated.props.children, { inMenu: true }));
}

export function PageActions({ children }: { children: ReactNode }) {
  const items = commandsOf(children).map((item, i) => ({
    key: String(item.key ?? i),
    row: item,
    menu: inMenu(item),
  }));
  // The header's other tracks (title, filter) share its width, so the header is what overflows.
  return (
    <OverflowRow
      items={items}
      measure="parent"
      className="page-actions"
      testId="page-actions"
      moreTestId="page-actions-more"
      menuTestId="page-actions-menu"
    />
  );
}
