// Copyright (c) 2026 Kenneth Stott
// Canary: 567c9b3f-581b-4f39-839b-082244dc6cd7
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { GlossaryTab } from "../../components/admin/GlossaryTab";

/** REQ-2259: the Ontology page of the Context group -- the ontology editor and graph. It is laid out
 * as the list pages are (`page-sticky-head`): the head and filters hold their place and the term
 * list, its panel, the graph or the imports fill to the bottom of the viewport. */
export function OntologyPage() {
  return (
    <div className="page page-sticky-head">
      <GlossaryTab />
    </div>
  );
}
