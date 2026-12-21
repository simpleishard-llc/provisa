// Copyright (c) 2026 Kenneth Stott
// Canary: e8f44d25-04da-4a6f-b89e-fda571ec1f01
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277: the Ontology page's term list, a column at the left of the term detail, is resized by
// its right edge (SplitHandle, useResizableSize) within these bounds.

/** The list's width before it is first dragged. */
export const TERM_LIST_WIDTH = 340;
/** The least: the status strip, the filters and the rows fit it without clipping. */
export const TERM_LIST_MIN = 280;
/** The most the list may take. */
export const TERM_LIST_MAX = 720;
/** The least the list leaves the rest of its row: the splitter's gutter and the term detail. */
export const TERM_DETAIL_MIN = 480;
/** Where the browser keeps the dragged width. */
export const TERM_LIST_WIDTH_KEY = "provisa.ontology.listWidth";
