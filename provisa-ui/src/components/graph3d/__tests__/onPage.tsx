// Copyright (c) 2026 Kenneth Stott
// Canary: 2b590a25-7536-4bf4-bc6c-a289a60685c0
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A snippet and the Product map's button as their page holds them: beside the dialog the page's link
// opens (REQ-2136), which the page draws once (GraphFavorite).

import type { ComponentProps } from "react";
import { GraphFavorite } from "../GraphFavorite";
import { OntologySnippet as Snippet, ProductMapButton as MapButton } from "../OntologyGraph";

export const OntologySnippet = (props: ComponentProps<typeof Snippet>) => (
  <>
    <Snippet {...props} />
    <GraphFavorite />
  </>
);

export const ProductMapButton = () => (
  <>
    <MapButton />
    <GraphFavorite />
  </>
);
